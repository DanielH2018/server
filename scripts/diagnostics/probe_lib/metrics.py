"""`probe.py metric`, `loki-query` and `loki-labels` -- Prometheus and Loki queries."""

import argparse
import json
import re
import sys as _sys
import time


from diagnostics.probe_lib.cli_parser import Subcommand, flag

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core
from lib import observability
from lib import prom_duration
from lib.exit_codes import PROBE_UNREADABLE
from lib.json_types import JsonObject, JsonValue, as_list, as_object
from diagnostics.probe_lib.core import (
    LOKI_STORE_HELP,
    LOKI_STORES,
    loki_request_url,
    pick_loki_store,
    searched_window_ns,
)
from lib.observability import loki_endpoint, prom_endpoint
from lib.obs_api import loki_labels_url, prom_query_url


# A range selector wider than what Prometheus holds silently returns the shorter span; `metric`
# measures what is held and says so.

_RANGE_SELECTOR = re.compile(r"\[\s*((?:\d+(?:ms|[smhdwy]))+)\s*(?::[^\]]*)?\]")

# One instant query: the prometheus IngressRoute admits only `/api/v1/query` and `/api/v1/targets`.
# `time()` is Prometheus' own clock.
SPAN_PROMQL = "time() - min(prometheus_tsdb_lowest_timestamp_seconds)"

# An empty TSDB reports a max-int sentinel, so the subtraction lands hugely negative; neither that
# nor an absurdly high value is a span.
_MAX_PLAUSIBLE_SPAN_S = 10 * 365 * 86400

# Retention sized exactly to the window falls a scrape short; only a shortfall past 1% warns.
_SHORTFALL_SLACK = 0.99


def requested_range_seconds(promql: str) -> float | None:
    """The longest range-selector window in `promql`, in seconds — None when it has none.

    The longest, because a query holding several selectors is truncated as soon as its
    widest one outruns retention.
    """
    found = (
        prom_duration.seconds(m.group(1)) for m in _RANGE_SELECTOR.finditer(promql)
    )
    spans = [s for s in found if s is not None]
    return max(spans) if spans else None


def covered_span_seconds(
    base: str, pin: str | None, client: observability.Client
) -> float | None:
    """Seconds of history this Prometheus holds, or None when that cannot be read.

    Every failure returns None, so a warning that cannot be computed stays silent rather than
    failing the `metric` command it annotates.
    """
    try:
        data = json.loads(client.fetch(prom_query_url(base, SPAN_PROMQL), resolve=pin))
        result = ((data.get("data") or {}).get("result")) or []
        span = float(result[0]["value"][1])
    except SystemExit, OSError, ValueError, KeyError, IndexError, TypeError:
        return None
    if not 0 < span < _MAX_PLAUSIBLE_SPAN_S:
        return None
    return span


def format_span(seconds: float) -> str:
    """A retention span as `11.5d` / `3.2h` / `45m`, matching how a selector is written."""
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds / size:.1f}".rstrip("0").rstrip(".") + unit
    return f"{seconds:.0f}s"


def truncation_warning(
    promql: str, base: str, pin: str | None, client: observability.Client
) -> str | None:
    """The one-line warning for a range query Prometheus cannot cover, else None."""
    requested = requested_range_seconds(promql)
    if requested is None:
        return None
    covered = covered_span_seconds(base, pin, client)
    if covered is None or covered >= requested * _SHORTFALL_SLACK:
        return None
    return (
        f"warning: covered span {format_span(covered)} of {format_span(requested)} "
        "requested — Prometheus retains less than this query asks for, so the window is "
        "truncated and any rate or ratio over it has the shorter denominator"
    )


def _label_text(series: JsonObject) -> str:
    """A series' labels as `a=1, b=2`, without `__name__`. Empty for a label-less series."""
    metric = as_object(series.get("metric") or {}, "metric")
    return ", ".join(f"{k}={v}" for k, v in sorted(metric.items()) if k != "__name__")


_MATRIX_ROWS = 200


def format_metric(data: JsonObject) -> str:
    """Human view of a Prometheus /api/v1/query result.

    One `<labels> = <value>` line per series (labels are the metric dict minus __name__); a single
    label-less series prints just the value, so scalars read cleanly. A matrix (range vector) shows
    each point after its time, and only the newest `_MATRIX_ROWS`. Empty result -> 'no data'.

    Replaces the recurring `… | python3 -c "…[print(r['metric'].get('X'),'=', r['value'][1]) …]"`
    reshapes.
    """
    d = as_object(data.get("data") or {}, "data")
    result = as_list(d.get("result") or [], "result")
    if d.get("resultType") == "scalar":  # result = [ts, "val"]
        return str(result[1]) if len(result) == 2 else "no data"
    if not result:
        return "no data"
    if d.get("resultType") == "matrix":
        rows = format_steps(result).splitlines()
        cut = len(rows) - _MATRIX_ROWS
        if cut > 0:
            note = f"({cut} earlier values not shown: narrow the range, widen the step, or pass --json)"
            rows = [note, *rows[cut:]]
        return "\n".join(rows) or "no data"
    lines = []
    for raw_series in result:
        series = as_object(raw_series, "series")
        key = _label_text(series)
        val = as_list(series["value"], "value")[1]
        lines.append(f"{key} = {val}" if key else str(val))
    return "\n".join(lines)


def format_steps(result: list[JsonValue]) -> str:
    """One `<UTC time> <labels> = <value>` line for each value of a stepped query, oldest first."""
    rows = []
    for raw_series in result:
        series = as_object(raw_series, "series")
        key = _label_text(series)
        for point in as_list(series.get("values") or [], "values"):
            ts, value = as_list(point, "point")
            rows.append((float(str(ts)), f"{key} = {value}" if key else str(value)))
    rows.sort(key=lambda row: row[0])
    return "\n".join(f"{_utc(ts)} {text}" for ts, text in rows)


def _utc(epoch_s: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch_s))


# A JSON line, which a reader may pipe to jq, and a line that opens with its own ISO date.
_KEEPS_ITS_START = re.compile(r"\{|\d{4}-\d\d-\d\d[T ]")


def _source(stream: JsonObject) -> str:
    """Who wrote a stream's lines, as `<container or program>@<machine>`."""
    labels = as_object(stream.get("stream") or {}, "stream labels")
    name = labels.get("container") or labels.get("program") or labels.get("job") or "?"
    return f"{name}@{labels['machine']}" if labels.get("machine") else str(name)


def format_loki(data: JsonObject) -> str:
    """Human view of a Loki result: log lines, a stepped query's timed values, or one value.

    Rows are sorted oldest -> newest across all streams or series, so the newest sits nearest
    the prompt. Each log line follows its UTC time, and `[<source>]` when the result holds more
    than one source. A line that opens with `{` or an ISO date prints as it is. An empty log
    query renders 'no logs', and an empty metric query 'no data'.
    """
    found = as_object(data.get("data") or {}, "data")
    result = as_list(found.get("result") or [], "result")
    if found.get("resultType") in ("vector", "scalar"):
        return core.redact_log_secrets(format_metric(data))
    if found.get("resultType") == "matrix":
        return core.redact_log_secrets(format_steps(result) or "no data")
    rows = []
    for raw_stream in result:
        stream = as_object(raw_stream, "stream")
        for entry in as_list(stream.get("values") or [], "values"):
            ts, line = as_list(entry, "value")
            rows.append((int(str(ts)), _source(stream), str(line)))
    if not rows:
        return "no logs"
    rows.sort(key=lambda r: r[0])
    several = len({source for _, source, _ in rows}) > 1
    lines = [
        line
        if _KEEPS_ITS_START.match(line)
        else f"{_utc(ts // 10**9)} {f'[{source}] ' if several else ''}{line}"
        for ts, source, line in rows
    ]
    # Loki keeps pre-redaction `_handle_signal_show_view` records (cast refresh_token) for 744h.
    return core.redact_log_secrets("\n".join(lines))


def limit_warning(data: JsonObject, limit: int) -> str | None:
    """The one-line warning for a log query that returned `limit` lines, else None.

    Loki stops at the limit and says nothing. A metric query is never cut this way, so only a
    `streams` result can warn.
    """
    found = as_object(data.get("data") or {}, "data")
    if found.get("resultType") != "streams":
        return None
    lines = sum(
        len(as_list(as_object(stream, "stream").get("values") or [], "values"))
        for stream in as_list(found.get("result") or [], "result")
    )
    if lines < limit:
        return None
    return (
        f"warning: returned {lines} lines, the --limit, and these are the newest; the window "
        "may hold more. Raise --limit, narrow the query, or read further back with --until"
    )


# The first `{...}` of a query. A quoted value may hold a brace.
_SELECTOR = re.compile(r'\{(?:[^"`}]|"(?:\\.|[^"\\])*"|`[^`]*`)*\}')


def empty_search_note(
    ns: argparse.Namespace, base: str, pin: str | None, client: observability.Client
) -> str | None:
    """Why the log search `ns` found nothing: a selector no stream has, or a filter no line passed.

    None when the store cannot say, so a note that cannot be computed stays silent.
    """
    selector = _SELECTOR.search(ns.logql)
    if not selector:
        return None
    start, end = searched_window_ns(ns.since, ns.until)

    def labels(query: str | None) -> list[str]:
        body = client.fetch(loki_labels_url(base, query, start, end), resolve=pin)
        return json.loads(body).get("data") or []

    try:
        if labels(selector.group()):
            note = f"{selector.group()} has lines in this window, and none passed the filter"
        else:
            note = (
                f"no stream matches {selector.group()} in this window; "
                f"the labels of this store are {', '.join(labels(None))}"
            )
    except SystemExit, OSError, ValueError, AttributeError, TypeError:
        return None
    if not ns.since and not ns.until:
        note += (
            ". The search covered the last hour only: pass --since to read further back"
        )
    return note


def run_query(
    ns: argparse.Namespace, client: observability.Client = observability.CLIENT
) -> int:
    """Fetch a metric / loki-query and print the formatted view, or the answer under `--json`.

    A refused query exits PROBE_UNREADABLE under `--json` too. The printed answer is redacted,
    because Loki holds the credentials the apps logged before Alloy redacted them.
    """
    if ns.cmd == "metric":
        base, pin = prom_endpoint()
        url = prom_query_url(base, ns.promql)
        formatter = format_metric
    else:
        store, note = pick_loki_store(ns.logql, ns.loki)
        if note:
            print(note, file=_sys.stderr)
        base, pin = loki_endpoint(store)
        # No `direction`: Loki's default `backward` is what makes
        # --limit return the NEWEST N lines, which format_loki then sorts oldest-first.
        url = loki_request_url(base, ns)
        formatter = format_loki
    timeout = getattr(ns, "timeout", None)
    if ns.dry_run:
        return core.print_dry_run(
            url, resolve=pin, timeout=timeout or observability.DEFAULT_TIMEOUT
        )
    data, err = client.json_object(url, resolve=pin, timeout=timeout)
    if err or data is None:
        return err or PROBE_UNREADABLE
    if ns.json:
        print(core.redact_log_secrets(json.dumps(data, ensure_ascii=False)))
        return 0
    if ns.cmd == "metric":
        # stderr, so a caller piping the value is unaffected while the reader still sees it.
        warning = truncation_warning(ns.promql, base, pin, client)
    else:
        warning = limit_warning(data, ns.limit)
    text = formatter(data)
    if text == "no logs":
        warning = empty_search_note(ns, base, pin, client)
    if warning:
        print(warning, file=_sys.stderr)
    print(text)
    return 0


def run_loki_labels(
    ns: argparse.Namespace, client: observability.Client = observability.CLIENT
) -> int:
    """Print the label names of one Loki store as the JSON it answers with."""
    base, pin = loki_endpoint(ns.loki)
    url = loki_labels_url(base)
    if ns.dry_run:
        return core.print_dry_run(url, resolve=pin)
    data, err = client.json_object(url, resolve=pin)
    if err or data is None:
        return err or PROBE_UNREADABLE
    print(json.dumps(data))
    return 0


def _metric_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("promql")
    flag(parser, "--json", "print raw JSON instead of the formatted view")


def _loki_query_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("logql")
    parser.add_argument(
        "--loki",
        choices=LOKI_STORES,
        default=None,
        help=LOKI_STORE_HELP
        + "; unset, `homelab` unless the query is the claude-code selector",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="how many lines to return (default 100). These are the NEWEST N, not the "
        "first N: a selector matching a busy stream and a quiet one spends the whole budget "
        "on the busy one, and the quiet stream's older lines never appear. Pin the pod in "
        "the selector, or raise --limit.",
    )
    parser.add_argument(
        "--since",
        help="how far back to look, e.g. 30m/6h/2d/1w, or an ISO date or time such as "
        "2026-12-22, read as UTC unless it names an offset. Loki defaults to ONE HOUR, and "
        "anything older simply returns nothing — an empty result reads as 'no logs' rather "
        "than 'you did not ask far enough back'.",
    )
    parser.add_argument(
        "--until",
        help="where the window ends, parsed like --since. `--since 8d --until 3d` reads from "
        "8 days ago to 3 days ago, and two dates name the same window on every run. Unset, the "
        "window ends now. A long metric range is slow, so read it in chunks of this.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="how many seconds to wait for the answer (default 60)",
    )
    parser.add_argument(
        "--step",
        help="evaluation step of a metric query, e.g. 5m. Each value prints after the UTC time "
        "it was evaluated at, and Loki moves the window's ends out to a multiple of the step. "
        "A step as long as the window asks for one value, at the window's end. Unset, Loki "
        "picks range/250, so --since 7d samples once every 2419s and steps over anything "
        "shorter.",
    )
    flag(parser, "--json", "print raw JSON instead of the log lines")


def _loki_labels_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--loki", choices=LOKI_STORES, default="homelab", help=LOKI_STORE_HELP
    )


METRIC = Subcommand(
    name="metric",
    aliases=("prom", "promql", "prom-query"),
    summary="Prometheus instant query",
    help="Prometheus instant query",
    arguments=_metric_arguments,
    run=run_query,
)
LOKI_QUERY = Subcommand(
    name="loki-query",
    aliases=("loki", "logs"),
    summary="Loki range query",
    help="Loki range query",
    arguments=_loki_query_arguments,
    run=run_query,
)
LOKI_LABELS = Subcommand(
    name="loki-labels",
    summary="Loki label names",
    help="Loki label names",
    arguments=_loki_labels_arguments,
    run=run_loki_labels,
)

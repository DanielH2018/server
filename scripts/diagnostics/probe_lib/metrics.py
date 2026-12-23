"""`probe.py metric` and `probe.py loki-query` -- Prometheus and Loki queries.

Split out of probe.py, which had grown to 1349 lines across thirteen subcommands.
"""

import argparse
import json
import re
import sys as _sys


from diagnostics.probe_lib.cli_parser import Subcommand, flag

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core
from lib import observability
from lib import prom_duration
from lib.exit_codes import PROBE_UNREADABLE
from lib.json_types import JsonObject, as_list, as_object
from diagnostics.probe_lib.core import (
    LOKI_STORE_HELP,
    LOKI_STORES,
    since_window_ns,
    pick_loki_store,
)
from lib.observability import loki_endpoint, prom_endpoint
from lib.obs_api import loki_query_url, prom_query_url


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


def format_metric(data: JsonObject) -> str:
    """Human view of a Prometheus /api/v1/query result.

    One `<labels> = <value>` line per series (labels are the metric dict minus __name__); a single
    label-less series prints just the value, so scalars read cleanly. A matrix (range vector) shows
    each series' latest point. Empty result -> 'no data'.

    Replaces the recurring `… | python3 -c "…[print(r['metric'].get('X'),'=', r['value'][1]) …]"`
    reshapes.
    """
    d = as_object(data.get("data") or {}, "data")
    result = as_list(d.get("result") or [], "result")
    if d.get("resultType") == "scalar":  # result = [ts, "val"]
        return str(result[1]) if len(result) == 2 else "no data"
    if not result:
        return "no data"
    lines = []
    for raw_series in result:
        series = as_object(raw_series, "series")
        metric = as_object(series.get("metric") or {}, "metric")
        labels = {k: v for k, v in metric.items() if k != "__name__"}
        key = ", ".join(f"{k}={v}" for k, v in sorted(labels.items()))
        if "value" in series:  # instant vector
            val = as_list(series["value"], "value")[1]
        else:  # matrix -> latest point
            vals = as_list(series.get("values") or [], "values")
            val = as_list(vals[-1], "point")[1] if vals else "?"
        lines.append(f"{key} = {val}" if key else str(val))
    return "\n".join(lines)


def format_loki(data: JsonObject) -> str:
    """Human view of a Loki query_range result: just the log lines.

    Sorted oldest -> newest across all streams (nanosecond-epoch timestamps), so the newest sits
    nearest the prompt. An empty result renders 'no logs'.

    Replaces the recurring `… | python3 -c "…for v in r['values']: print(v[1])"`.
    """
    rows = []
    result = as_object(data.get("data") or {}, "data").get("result") or []
    for stream in as_list(result, "result"):
        values = as_object(stream, "stream").get("values") or []
        for entry in as_list(values, "values"):
            ts, line = as_list(entry, "value")
            rows.append((int(str(ts)), str(line)))
    if not rows:
        return "no logs"
    rows.sort(key=lambda r: r[0])
    # Loki keeps pre-redaction `_handle_signal_show_view` records (cast refresh_token) for 744h;
    # `--json` streams raw and stays unredacted.
    return core.redact_log_secrets("\n".join(line for _, line in rows))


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


def run_query(
    ns: argparse.Namespace, client: observability.Client = observability.CLIENT
) -> int:
    """Fetch a metric / loki-query and print the formatted view (the default).

    `--json` and `--dry-run` never reach here — they take the raw streaming path.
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
        # `metric` shares this function and its subparser declares no --since, so read the
        # attribute defensively. No `direction`: Loki's default `backward` is what makes
        # --limit return the NEWEST N lines, which format_loki then sorts oldest-first.
        # run_alerts asks for the same end explicitly (`direction=backward`), since `forward`
        # spends a capped window's whole limit on its oldest lines.
        start, end = since_window_ns(
            getattr(ns, "since", None), getattr(ns, "until", None)
        )
        url = loki_query_url(
            base, ns.logql, ns.limit, start=start, end=end, step=ns.step
        )
        formatter = format_loki
    data, err = client.json_object(
        url, resolve=pin, timeout=getattr(ns, "timeout", None)
    )
    if err or data is None:
        return err or PROBE_UNREADABLE
    if ns.cmd == "metric":
        # stderr, so a caller piping the value is unaffected while the reader still sees it.
        warning = truncation_warning(ns.promql, base, pin, client)
    else:
        warning = limit_warning(data, ns.limit)
    if warning:
        print(warning, file=_sys.stderr)
    print(formatter(data))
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
        help="how far back to look, e.g. 30m/6h/2d/1w. Loki defaults to ONE HOUR, and "
        "anything older simply returns nothing — an empty result reads as 'no logs' rather "
        "than 'you did not ask far enough back'.",
    )
    parser.add_argument(
        "--until",
        help="where the window ends, parsed like --since: how far back from now, e.g. "
        "3h/2d. `--since 8d --until 3d` reads from 8 days ago to 3 days ago. Unset, the "
        "window ends now. A long metric range is slow, so read it in chunks of this.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        help="curl --max-time in seconds for the formatted view (default 10). `--json` and "
        "`--dry-run` run the stream path, which uses the 10s default.",
    )
    parser.add_argument(
        "--step",
        help="evaluation step of a metric query, e.g. 5m. Unset, Loki picks range/250, so "
        "--since 7d samples once every 2419s and steps over anything shorter.",
    )
    flag(parser, "--json", "print raw JSON instead of the log lines")


METRIC = Subcommand(
    name="metric",
    summary="Prometheus instant query",
    help="Prometheus instant query",
    arguments=_metric_arguments,
    run=run_query,
)
LOKI_QUERY = Subcommand(
    name="loki-query",
    summary="Loki range query",
    help="Loki range query",
    arguments=_loki_query_arguments,
    run=run_query,
)

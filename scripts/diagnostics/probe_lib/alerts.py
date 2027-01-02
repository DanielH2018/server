"""`probe.py alerts` -- firing-alert history from Prometheus, collapsed to episodes.

One `query_range` over `--days` returns a sample for every step an alert was firing. Each
series' consecutive samples are one episode; a gap longer than the splitting gap starts the
next. Prometheus keeps 30 days (`observability_prometheus_retention`), and less once its size
cap (`observability_prometheus_retention_size`) binds or its volume is rebuilt. A window longer
than what it holds prints a stderr warning naming the age of the oldest sample.

Shadow alerts are listed and marked: Alertmanager pages nobody for them, and this is where
their history is read. Watchdog fires always and is left out.

Two series hold the history. `ALERTS` has the metric rules' alerts, and `homelab_log_alert` has
the log rules' alerts, which monitor-bridge copies from the loki-homelab ruler every five
minutes. An alert Alertmanager holds that neither series shows firing is listed under the
history, except with `--json`: a log alert minutes old, or a copy that stopped. `probe.py
monitors` answers "what is firing" from both planes.
"""

import argparse
import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TypedDict
from urllib.parse import urlencode

import sys as _sys


from diagnostics.probe_lib.cli_parser import Subcommand, flag

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import alertmanager_api, core, metrics, monitors, pi_plane
from lib import observability
from lib.inventory_lists import PI_HOST
from lib.observability import prom_endpoint
from diagnostics.probe_lib.health_alerts import alert_subject, series_labels, to_float
from lib.exit_codes import PROBE_UNREADABLE
from lib.json_types import JsonObject, as_list, as_object, as_object_list
from lib.progress import count_line

LOG_ALERTS = "homelab_log_alert"
QUERY = f'{{__name__=~"ALERTS|{LOG_ALERTS}",alertstate="firing",alertname!="Watchdog"}}'
# Prometheus refuses over 11,000 points per series, so the step widens with the window.
MAX_POINTS = 10_000
MIN_STEP_S = 60
# Two missed steps split an episode, so one skipped rule evaluation does not.
_GAP_STEPS = 2
# monitor-bridge reads the ruler every 300s, so a restart or a failed read leaves a hole in
# `LOG_ALERTS` while the alert still fires. Two missed reads do not split an episode.
_LOG_GAP_S = 900


class Episode(TypedDict):
    """One firing episode. `alertname` is `alert_subject`'s, so it can name a check too."""

    alertname: str
    service: str
    severity: str
    shadow: bool
    first_s: float
    last_s: float
    samples: int


def step_seconds(days: float) -> int:
    """The query step for a `days` window: MIN_STEP_S, widened to stay under MAX_POINTS."""
    return max(MIN_STEP_S, math.ceil(days * 86400 / MAX_POINTS))


def range_url(base: str, days: float, now: float, query: str = QUERY) -> str:
    """The `query_range` URL for `query` over the `days` before epoch `now`, at `step_seconds`."""
    params = {
        "query": query,
        "start": f"{now - days * 86400:.0f}",
        "end": f"{now:.0f}",
        "step": f"{step_seconds(days)}s",
    }
    return f"{base}/api/v1/query_range?" + urlencode(params)


def keep_series(
    labels: Mapping[str, str], check: str | None, pi_jobs: set[str] | None
) -> bool:
    """Whether `--check` and `--pi` admit an alert series with `labels`. Pure.

    `check` is a substring of the alert name or its `service`; `pi_jobs` is None without
    `--pi`, else the Pi's scrape jobs. A Pi alert carries one of those jobs, or names the Pi
    as its `service` (PiMemoryLow, the Pi's heartbeat rules).
    """
    if check:
        needle = check.lower()
        names = (alert_subject(labels), labels.get("service", ""))
        if not any(needle in n.lower() for n in names):
            return False
    if pi_jobs is not None:
        return labels.get("job") in pi_jobs or labels.get("service") == PI_HOST
    return True


def alert_episodes(
    result: Sequence[JsonObject], step_s: float, gap_s: float | None = None
) -> list[Episode]:
    """Collapse a `query_range` matrix into firing episodes, newest-ending first. Pure.

    `result` is the response's `data.result`. Series that share an alert name, `service`,
    severity and shadow flag are merged first, so an alert firing per instance or per cgroup
    is one row rather than several identical ones. Samples within the splitting gap of each
    other are one episode: `gap_s` when the operator pins it, else `_GAP_STEPS` query steps, or
    `_LOG_GAP_S` for a log alert when that is longer.
    `samples` counts the distinct steps the alert fired at. Returns dicts {alertname, service,
    severity, shadow, first_s, last_s, samples}.
    """
    merged: defaultdict[tuple[str, str, str, bool], set[float]] = defaultdict(set)
    from_logs = set()
    for series in result:
        labels = series_labels(series)
        key = (
            alert_subject(labels),
            labels.get("service", "?"),
            labels.get("severity", "?"),
            labels.get("shadow") == "true",
        )
        if labels.get("__name__") == LOG_ALERTS:
            from_logs.add(key)
        merged[key].update(
            to_float(as_list(sample, "sample")[0])
            for sample in as_list(series.get("values") or [], "values")
        )
    episodes: list[Episode] = []
    for key, times in merged.items():
        alertname, service, severity, shadow = key
        gap = step_s * _GAP_STEPS
        if key in from_logs:
            gap = max(gap, _LOG_GAP_S)
        if gap_s is not None:
            gap = gap_s
        ep: Episode | None = None
        for t in sorted(times):
            if ep is not None and t - ep["last_s"] <= gap:
                ep["last_s"] = t
                ep["samples"] += 1
                continue
            ep = {
                "alertname": alertname,
                "service": service,
                "severity": severity,
                "shadow": shadow,
                "first_s": t,
                "last_s": t,
                "samples": 1,
            }
            episodes.append(ep)
    episodes.sort(key=lambda e: (e["last_s"], e["first_s"]), reverse=True)
    return episodes


def history_shortfall_warning(days: float, held_s: float | None) -> str | None:
    """The stderr line for a `days` window longer than the `held_s` seconds Prometheus holds.

    None when the history covers the window, or when `held_s` is None because the span could
    not be read. Pure.
    """
    requested = days * 86400
    if held_s is None or held_s >= requested * metrics._SHORTFALL_SLACK:
        return None
    return (
        f"warning: the oldest sample Prometheus holds is {metrics.format_span(held_s)} old, "
        f"short of the {days:g}d requested, so no episode before then is listed"
    )


def _fmt_utc(s: float) -> str:
    return datetime.fromtimestamp(s, UTC).strftime("%Y-%m-%d %H:%M")


def _fmt_utc_end(first_s: float, last_s: float) -> str:
    """The episode's end, dropping the date when it matches the start's."""
    start, end = _fmt_utc(first_s), _fmt_utc(last_s)
    return end[11:] if end[:10] == start[:10] else end


def _fmt_duration(secs: float, step_s: float) -> str:
    if secs < step_s:
        return "1 step"
    if secs < 3600:
        return f"{round(secs / 60)}m"
    if secs < 86400:
        return f"{secs / 3600:.1f}h"
    return f"{secs / 86400:.1f}d"


def _episode_row(e: Episode, name: str, width: int, step_s: float) -> str:
    span = f"{_fmt_utc(e['first_s'])} -> {_fmt_utc_end(e['first_s'], e['last_s'])}"
    dur = _fmt_duration(e["last_s"] - e["first_s"], step_s)
    tag = " shadow" if e["shadow"] else ""
    return f"{span:<36} {dur:>6}  {name:<{width}}  {e['severity']}{tag}"


def format_alert_episodes(
    episodes: Sequence[Episode],
    days: float,
    step_s: float,
    now: float,
    show_all: bool = False,
) -> str:
    """A count line, then one row per `service/alertname`, still-firing ones first. Pure.

    A row carries the alert's episode count and total firing time. An alert is still firing
    when its newest sample is within `_GAP_STEPS` query steps of `now`. `show_all` lists every
    episode, newest first, with both ends of each, in place of the grouped rows. An empty
    list renders an all-clear line naming the window.
    """
    if not episodes:
        return f"no firing alerts in the last {days:g}d"
    groups: defaultdict[str, list[Episode]] = defaultdict(list)
    for e in episodes:
        groups[f"{e['service']}/{e['alertname']}"].append(e)
    newest = {name: max(e["last_s"] for e in eps) for name, eps in groups.items()}
    live = {
        name for name, last_s in newest.items() if now - last_s <= step_s * _GAP_STEPS
    }
    states = count_line("firing now" if name in live else "cleared" for name in groups)
    head = (
        f"{len(episodes)} firing episode(s) of {len(groups)} alert(s) ({states}), "
        f"last {days:g}d, times UTC, {step_s}s resolution (Prometheus)"
    )
    if show_all:
        names = [f"{e['service']}/{e['alertname']}" for e in episodes]
        width = max(len(n) for n in names)
        rows = [
            _episode_row(e, n, width, step_s)
            for e, n in zip(episodes, names, strict=True)
        ]
        return "\n".join([head, "", *rows])
    ordered = sorted(groups, key=lambda n: (n not in live, -newest[n]))
    width = max(len(n) for n in ordered)
    rows = []
    for name in ordered:
        eps = groups[name]
        total = sum(max(e["last_s"] - e["first_s"], step_s) for e in eps)
        severities = "/".join(sorted({e["severity"] for e in eps}))
        tag = " shadow" if any(e["shadow"] for e in eps) else ""
        now_tag = "  firing now" if name in live else ""
        rows.append(
            f"{name:<{width}}  {len(eps):>3}x {_fmt_duration(total, step_s):>6}  "
            f"{severities}{tag}{now_tag}"
        )
    return "\n".join([head + "; --all to list every episode", "", *rows])


def still_firing(
    recorded: Sequence[JsonObject], now: float, step_s: float
) -> list[JsonObject]:
    """The series in `recorded` with a sample in the last `_GAP_STEPS` query steps. Pure."""

    def newest(series: JsonObject) -> float:
        values = as_list(series.get("values") or [], "values")
        return to_float(as_list(values[-1], "sample")[0]) if values else 0.0

    return [s for s in recorded if now - newest(s) <= step_s * _GAP_STEPS]


def format_unrecorded(held: Sequence[Mapping[str, str]] | str) -> str:
    """The alerts Alertmanager holds that the history does not show firing. Pure.

    `held` is their label sets, or a string saying why Alertmanager went unread. No such alert
    is an empty string.
    """
    if isinstance(held, str):
        return f"Alertmanager unread, so an alert missing from the history is unknown: {held}"
    if not held:
        return ""
    rows = sorted(
        f"  {labels.get('service', '?')}/{alert_subject(labels)}  "
        f"{labels.get('severity', '?')}" + (" shadow" if labels.get("shadow") else "")
        for labels in held
    )
    head = (
        f"{len(rows)} alert(s) Alertmanager holds that the history does not show firing "
        "(a log alert takes up to 7 minutes to reach it)"
    )
    return "\n".join([head, *rows])


def run_alerts(
    ns: argparse.Namespace,
    now: float | None = None,
    client: observability.Client = observability.CLIENT,
) -> int:
    """Read both alert series over `--days`, print their episodes, then the alerts they lack.

    Exit 0 whenever the history was read, whatever it holds; PROBE_UNREADABLE when it was not.
    An unread Alertmanager prints a line and leaves the code alone.
    """
    base, pin = prom_endpoint()
    now = now if now is not None else datetime.now(UTC).timestamp()
    url = range_url(base, ns.days, now)
    am_base, am_pin = alertmanager_api.endpoint()
    held_url = alertmanager_api.active_alerts_url(am_base)
    if ns.dry_run:
        core.print_dry_run(url, resolve=pin)
        return core.print_dry_run(held_url, resolve=am_pin)
    try:
        data = as_object(client.parsed(url, resolve=pin), "ALERTS response")
    except observability.Unreadable:
        return PROBE_UNREADABLE  # Unreadable printed its own message
    if data.get("status") != "success":
        detail = data.get("error") or f"status {data.get('status')!r}"
        print(f"ALERTS history unread: {detail}", file=_sys.stderr)
        return PROBE_UNREADABLE
    pi_jobs = (
        set(
            pi_plane.declared_pi_job_names(
                pi_plane.PROMETHEUS_TEMPLATE_PATH.read_text()
            )
        )
        if ns.pi
        else None
    )
    payload = as_object(data.get("data") or {}, "ALERTS data")
    recorded = as_object_list(payload.get("result") or [], "ALERTS result")
    result = [s for s in recorded if keep_series(series_labels(s), ns.check, pi_jobs)]
    step_s = step_seconds(ns.days)
    gap_s = None if ns.gap_min is None else ns.gap_min * 60
    episodes = alert_episodes(result, step_s, gap_s)
    warning = history_shortfall_warning(
        ns.days, metrics.covered_span_seconds(base, pin, client)
    )
    if warning:
        print(warning, file=_sys.stderr)
    if ns.json:
        print(json.dumps(episodes))
    else:
        print(format_alert_episodes(episodes, ns.days, step_s, now, ns.all))
        held = monitors.read_held(held_url, am_pin, client)
        if not isinstance(held, str):
            unrecorded = monitors.alertmanager_only(
                still_firing(recorded, now, step_s), held
            )
            held = [
                labels
                for labels in (series_labels({"metric": found}) for found in unrecorded)
                if labels.get("alertname") != monitors.WATCHDOG
                and keep_series(labels, ns.check, pi_jobs)
            ]
        if tail := format_unrecorded(held):
            print(tail)
    return 0


def _arguments(parser: argparse.ArgumentParser) -> None:
    window = parser.add_mutually_exclusive_group()
    window.add_argument(
        "--days",
        type=float,
        default=7,
        help="lookback window in days (default 7). A window past what Prometheus holds, 30d "
        "at most by its time cap, warns with the oldest sample's age",
    )
    window.add_argument(
        "--since",
        dest="days",
        type=lambda text: core.parse_duration_seconds(text) / 86400,
        default=argparse.SUPPRESS,
        metavar="AGE",
        help="the same window as a duration, e.g. 6h or 7d",
    )
    parser.add_argument(
        "--check", help="filter to alerts whose name or service contains this substring"
    )
    flag(
        parser,
        "--pi",
        "scope to alerts attributable to daniel-pi0: a `job` among the Pi's scrape jobs in "
        "observability's prometheus.yml.j2 (the k8s_pi_client_ip targets), or "
        "`service=daniel-pi0`",
    )
    parser.add_argument(
        "--gap-min",
        type=float,
        help="minutes without a firing sample that split one episode from the next "
        "(default two query steps, and at least 15 minutes for a log alert)",
    )
    flag(
        parser,
        "--all",
        "list every episode with its start and end, not one row per alert",
    )
    flag(parser, "--json", "print episodes as JSON (epoch-second times)")


ALERTS = Subcommand(
    name="alerts",
    summary="firing-alert history from Prometheus as episodes, metric and log rules alike; "
    "`monitors` answers what is firing",
    help="firing-alert history from Prometheus as episodes, metric and log rules alike; "
    "`monitors` answers what is firing",
    arguments=_arguments,
    run=run_alerts,
    exits=(
        "the history was read, whatever it holds",
        "never, because a firing episode is history rather than a failure",
    ),
)

"""`probe.py check-trial` -- where the two general check rules and the per-check rules disagree.

`CheckFailed` and `CheckNotReporting` run in shadow over the installed check list beside each
check's own rules (docs/monitoring/alerting/alert-plane-rules.md, *The installed check list*). This
reads `ALERTS` over `--days` and compares the two per host, check and kind of fault. The window
starts for each host at the first sample of its list, so a day before the trial is no difference.

A verdict that the list says another alert judges (`own_rule`) is not compared. An old alert whose
check the list does not hold is named apart, since the new rules never look at it. The module goes
when the trial ends.
"""

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import NamedTuple

from diagnostics.probe_lib import alerts, core, metrics
from diagnostics.probe_lib.cli_parser import Subcommand, flag
from diagnostics.probe_lib.health_alerts import series_labels, to_float
from lib import observability
from lib.exit_codes import (
    PROBE_FAILED,
    PROBE_NOT_APPLICABLE,
    PROBE_OK,
    PROBE_UNREADABLE,
)
from lib.json_types import JsonObject, as_list, as_object, as_object_list
from lib.obs_api import prom_query_url
from lib.observability import prom_endpoint

EXPECTED = "homelab_check_expected_deadline_seconds"
FIRING = (
    'ALERTS{alertstate="firing",check!="",origin!="",alertname!="WarningUnresolved"}'
)
LISTED = f"count by (origin) ({EXPECTED})"
NEW_RULES = {"CheckFailed": "failed", "CheckNotReporting": "silent"}
# The rules evaluate at offsets inside one interval, so an edge can differ by a step or two.
EDGE_S = 300


class Subject(NamedTuple):
    """What one comparison is about; `kind` is `failed` or `silent`."""

    origin: str
    check: str
    kind: str


class Row(NamedTuple):
    """How long each side fired for one subject, in seconds."""

    subject: Subject
    old_s: float
    new_s: float
    old_only_s: float
    new_only_s: float
    first_s: float
    unmatched: bool

    @property
    def differs(self) -> bool:
        """Whether an episode is on one side alone, however short, or lasted longer on one."""
        return self.unmatched or max(self.old_only_s, self.new_only_s) > EDGE_S


class Trial(NamedTuple):
    """The comparison: a row per subject that fired, and the old alerts the list leaves out."""

    rows: list[Row]
    unlisted: list[str]


def _times(series: JsonObject) -> set[float]:
    return {
        to_float(as_list(sample, "sample")[0])
        for sample in as_list(series.get("values") or [], "values")
    }


def _unmatched(times: set[float], other: set[float], step_s: float) -> bool:
    """Whether an unbroken run of `times` has no sample of `other` within `EDGE_S` of it."""
    runs: list[list[float]] = []
    for t in sorted(times):
        if runs and t - runs[-1][-1] <= 2 * step_s:
            runs[-1].append(t)
        else:
            runs.append([t])
    return any(
        not any(run[0] - EDGE_S <= t <= run[-1] + EDGE_S for t in other) for run in runs
    )


def compare(
    firing: Sequence[JsonObject],
    listed: Sequence[JsonObject],
    expected: Sequence[JsonObject],
    step_s: float,
) -> Trial:
    """Compare the old and the new alerts in three query results. Pure.

    Args:
        firing: The `FIRING` range result.
        listed: The `LISTED` range result, which dates each host's list.
        expected: The instant result of `EXPECTED`.
        step_s: The range queries' step.
    """
    since = {
        series_labels(series)["origin"]: min(_times(series))
        for series in listed
        if series.get("values")
    }
    own_rule = {
        (labels["origin"], labels["check"]): labels.get("own_rule")
        for labels in map(series_labels, expected)
    }
    old: defaultdict[Subject, set[float]] = defaultdict(set)
    new: defaultdict[Subject, set[float]] = defaultdict(set)
    unlisted = set()
    for series in firing:
        labels = series_labels(series)
        name, origin, check = labels["alertname"], labels["origin"], labels["check"]
        times = {t for t in _times(series) if t >= since.get(origin, float("inf"))}
        if not times:
            continue
        if name in NEW_RULES:
            new[Subject(origin, check, NEW_RULES[name])] |= times
        elif (origin, check) not in own_rule:
            unlisted.add(f"{origin}/{check} {name}")
        elif own_rule[origin, check] != name:
            silent = name.endswith("NotReporting") or name == "HostCheckOverdue"
            old[Subject(origin, check, "silent" if silent else "failed")] |= times
    rows = []
    for subject in sorted(old.keys() | new.keys()):
        before, after = old[subject], new[subject]
        rows.append(
            Row(
                subject,
                len(before) * step_s,
                len(after) * step_s,
                len(before - after) * step_s,
                len(after - before) * step_s,
                min(before | after),
                _unmatched(before, after, step_s) or _unmatched(after, before, step_s),
            )
        )
    return Trial(rows, sorted(unlisted))


def format_trial(trial: Trial, checks: int, show_all: bool) -> str:
    """A count line, a row per disagreement (`show_all`: per subject), then the unlisted. Pure."""
    differing = [row for row in trial.rows if row.differs]
    lines = [
        f"{checks} checks listed; {len(trial.rows)} fired, {len(differing)} differ"
        + ("" if show_all else "; --all to list those that agree")
    ]
    for row in trial.rows if show_all else differing:
        first = datetime.fromtimestamp(row.first_s, UTC).strftime("%m-%d %H:%M")
        lines.append(
            f"{row.subject.origin}/{row.subject.check} {row.subject.kind}: "
            f"old {row.old_s / 60:.0f}m, new {row.new_s / 60:.0f}m, "
            f"old alone {row.old_only_s / 60:.0f}m, new alone {row.new_only_s / 60:.0f}m, "
            f"first {first} UTC"
        )
    if trial.unlisted:
        lines.append("fired for a check the list does not hold:")
        lines += [f"  {entry}" for entry in trial.unlisted]
    return "\n".join(lines)


def run_check_trial(
    ns: argparse.Namespace,
    now: float | None = None,
    client: observability.Client = observability.CLIENT,
) -> int:
    """Print the comparison over `--days`; exit 0 when the two sides agree and 1 when not."""
    base, pin = prom_endpoint()
    now = now if now is not None else datetime.now(UTC).timestamp()
    urls = (
        alerts.range_url(base, ns.days, now, FIRING),
        alerts.range_url(base, ns.days, now, LISTED),
        prom_query_url(base, EXPECTED),
    )
    if ns.dry_run:
        for url in urls:
            core.print_dry_run(url, resolve=pin)
        return PROBE_OK
    results = []
    for url in urls:
        try:
            data = as_object(client.parsed(url, resolve=pin), "Prometheus response")
        except observability.Unreadable:
            return PROBE_UNREADABLE  # Unreadable printed its own message
        if data.get("status") != "success":
            print(f"check-trial unread: {data.get('error')}", file=sys.stderr)
            return PROBE_UNREADABLE
        payload = as_object(data.get("data") or {}, "Prometheus data")
        results.append(as_object_list(payload.get("result") or [], "Prometheus result"))
    warning = alerts.history_shortfall_warning(
        ns.days, metrics.covered_span_seconds(base, pin, client)
    )
    if warning:
        print(warning, file=sys.stderr)
    if not results[2]:
        print("no host exports a check list")
        return PROBE_NOT_APPLICABLE
    trial = compare(*results, step_s=alerts.step_seconds(ns.days))
    if ns.json:
        rows = [row.subject._asdict() | row._asdict() for row in trial.rows]
        for row in rows:
            del row["subject"]
        print(json.dumps({"rows": rows, "unlisted": trial.unlisted}))
    else:
        print(format_trial(trial, len(results[2]), ns.all))
    return PROBE_FAILED if any(row.differs for row in trial.rows) else PROBE_OK


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--days", type=float, default=7, help="lookback window in days (default 7)"
    )
    flag(
        parser, "--all", "list every check that fired, not only where the rules differ"
    )
    flag(parser, "--json", "print the comparison as JSON, durations in seconds")


CHECK_TRIAL = Subcommand(
    name="check-trial",
    summary="where the two general check rules and the per-check rules fired differently",
    help="where CheckFailed and CheckNotReporting fired differently from each check's own "
    "rules, per host and check",
    arguments=_arguments,
    run=run_check_trial,
    exits=(
        "every episode fired on both sides, to within 5 minutes per check",
        "an episode fired on one side alone, or for longer on one side",
    ),
)

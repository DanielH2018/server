"""`probe.py monitors --checks [NAME]` — each monitor-bridge check's live verdict and why.

`monitors` lists what fires. A check can be quiet without being healthy: skipped behind a down
gate, or missing its rule in `bridge-exporter.yaml`. Sessions read
those cases by hand through `probe.py metric`. This prints one line per exported check:
its value, the age of its last run, and its notes:

- `down` and the members the row names, from `homelab_check_success` and `homelab_check_detail`,
  then `rule <Alert>` for each `bridge-exporter.yaml` rule that selects the row;
- `skipped: gate <g> down`, when the row's gate in `check_table.CHECKS` is itself an exported
  row reading 0. A gate with no exported row reads as up, as the bridge
  treats it;
- `stale`, when the last run is older than the row's own `homelab_check_deadline_seconds`;
- `no rule`, when `bridge-exporter.yaml` names no `check="<row>"`: that row never pages;
- `not in this checkout`, when Prometheus exports a row that this checkout's `check_table.py`
  lacks. The rules file is read from the same checkout, which predates the row, so its rule
  is unknown here rather than absent.

A table row with no series reads `not exported`.
Exit 1 when a row is down or stale (a skipped row is its gate's page), 75 when Prometheus could
not be read or holds no check series.
"""

import argparse
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from diagnostics.probe_lib import core
from lib import observability
from lib.obs_api import prom_query_url
from lib import yaml_fast
from lib.exit_codes import PROBE_FAILED, PROBE_OK
from lib.json_types import JsonObject, JsonValue, as_object, as_object_list, text_or
from lib.repo_paths import REPO
from renderer.template_filters.py_table import py_table

CHECK_QUERY = (
    '{__name__=~"homelab_check_(success|last_run_timestamp_seconds|deadline_seconds|detail)",'
    'job="monitor-bridge"}'
)
CHECK_TABLE = REPO / "k8s" / "roles" / "monitor-bridge" / "files" / "check_table.py"
RULES = (
    REPO
    / "k8s"
    / "roles"
    / "observability"
    / "files"
    / "rules"
    / "bridge-exporter.yaml"
)

_RULED = re.compile(r'check="([^"]+)"')


@dataclass
class Row:
    """One check's exported series."""

    value: float | None = None
    last_run: float | None = None
    deadline: float | None = None
    details: list[str] = field(default_factory=list)


def rows_of(result: list[dict]) -> dict[str, Row]:
    """Each check's series from the response to `CHECK_QUERY`."""
    rows: dict[str, Row] = {}
    for s in result:
        labels = s.get("metric") or {}
        name, metric = labels.get("check"), labels.get("__name__", "")
        if not name:
            continue
        row = rows.setdefault(name, Row())
        value = float(s["value"][1])
        if metric == "homelab_check_success":
            row.value = value
        elif metric == "homelab_check_last_run_timestamp_seconds":
            row.last_run = value
        elif metric == "homelab_check_deadline_seconds":
            row.deadline = value
        elif metric == "homelab_check_detail":
            row.details.append(labels.get("detail", "?"))
    return rows


def gates(source: str) -> dict[str, str]:
    """Each table row's gate, from `check_table.py`'s source."""
    return {r["name"]: r["gate"] for r in py_table(source, "CHECKS") if r.get("gate")}


def rules_by_check(rules_text: str) -> dict[str, list[str]]:
    """Each check `bridge-exporter.yaml` selects, mapped to the alerts whose `expr` selects it."""
    alerts: dict[str, list[str]] = {}
    document = as_object(yaml_fast.parse_yaml(rules_text), "rules file")
    for group in as_object_list(document["groups"], "groups"):
        for rule in as_object_list(group["rules"], "rules"):
            if "alert" not in rule:
                continue
            for check in _RULED.findall(text_or(rule["expr"])):
                alerts.setdefault(check, []).append(text_or(rule["alert"]))
    return alerts


def report(
    rows: dict[str, Row],
    *,
    table_gates: dict[str, str],
    table_names: list[str],
    rules: dict[str, list[str]],
    now: float,
    only: str = "",
) -> tuple[str, int]:
    """The text view and the exit code."""
    names = [n for n in sorted(set(rows) | set(table_names)) if only in n]
    if only and not names:
        raise core.UsageError(f"monitors --checks: no check matches {only!r}")
    counts = {"up": 0, "down": 0, "skipped": 0, "stale": 0, "not exported": 0}
    lines = []
    for name in names:
        row = rows.get(name)
        if row is None or row.value is None:
            counts["not exported"] += 1
            lines.append(f"  {name:<28}-  not exported")
            continue
        notes = []
        gate = table_gates.get(name)
        gate_row = rows.get(gate) if gate else None
        if gate_row is not None and gate_row.value == 0:
            state = "skipped"
            notes.append(f"skipped: gate {gate} down")
        elif row.value == 0:
            state = "down"
            notes.append(
                "down" + (f": {', '.join(sorted(row.details))}" if row.details else "")
            )
            notes += [f"rule {alert}" for alert in rules.get(name, [])]
        else:
            state = "up"
        age = None if row.last_run is None else int(now - row.last_run)
        if age is None or (row.deadline is not None and age > row.deadline):
            notes.append(f"stale: past {int(row.deadline or 0)}s")
            if state == "up":
                state = "stale"
        if name not in table_names:
            notes.append("not in this checkout's check table, pull to read its rule")
        elif name not in rules:
            notes.append("no rule in bridge-exporter.yaml, never pages")
        counts[state] += 1
        when = "never" if age is None else f"{core.age_phrase(age)} ago"
        lines.append(
            f"  {name:<28}{int(row.value)}  {when:<10}{'; '.join(notes)}".rstrip()
        )
    head = ", ".join(f"{n} {k}" for k, n in counts.items() if n) or "0 checks"
    out = [f"{len(names)} checks: {head}"]
    out.append(f"  {'check':<28}v  {'last run':<10}note")
    bad = counts["down"] or counts["stale"]
    return "\n".join(out + lines), PROBE_FAILED if bad else PROBE_OK


def _result(data: JsonObject) -> list[JsonObject]:
    """The series list of a Prometheus query response."""
    return as_object_list(
        as_object(data["data"], "Prometheus data")["result"], "Prometheus result"
    )


def print_checks(
    ns: argparse.Namespace,
    now: float | None = None,
    fetch: Callable[..., JsonValue] | None = None,
) -> int:
    """Read the check series, print the table, return the exit code."""
    now = time.time() if now is None else now
    fetch = fetch or observability.CLIENT.parsed
    base, pin = observability.prom_endpoint()
    url = prom_query_url(base, CHECK_QUERY)
    if ns.dry_run:
        return core.print_dry_run(url, resolve=pin)
    data = as_object(fetch(url, resolve=pin), "Prometheus response")
    if data.get("status") != "success":
        raise observability.Unreadable(
            f"monitors --checks: Prometheus answered {data.get('error') or data.get('status')!r}"
        )
    rows = rows_of(_result(data))
    if not rows:
        raise observability.Unreadable(
            f"monitors --checks: Prometheus holds no series for {CHECK_QUERY}"
        )
    source = CHECK_TABLE.read_text()
    text, code = report(
        rows,
        table_gates=gates(source),
        table_names=[r["name"] for r in py_table(source, "CHECKS")],
        rules=rules_by_check(RULES.read_text()),
        now=now,
        only=ns.checks,
    )
    print(text)
    return code

#!/usr/bin/env python3
"""A ported dashboard querying labels this cluster never exports renders "No data" forever.

Two ports drifted from what the cluster actually emits, and neither failure is visible from a
green deploy — Grafana provisions the board, the panels build a query, and the query matches
nothing.

  Security/  The CrowdSec boards came from an upstream that labels each agent `machine`,
             which this cluster's Prometheus never exports.
  AI/        The OTEL collector ships Claude Code logs to the stack-native Loki
             (`endpoint: http://loki:3100/otlp`, observability/templates/config/otel-collector.yaml.j2), which
             Grafana provisions as uid `loki`. The `loki-homelab` uid holds the fleet's syslog —
             the Deploys ANNOTATION belongs there, and every log PANEL does not.

Two more rules read every board. A count over `[$__interval]` needs a panel minimum that holds
two scrapes, because `increase()` over one sample returns nothing. A query over `[$__range]` is
asked once or pins its window with `@ end()`, because at each earlier step it also counts what
lies before the chosen range.

Run: uv run pytest tests/services/dashboards/test_dashboard_queries_match_this_clusters_labels.py
"""

import functools
import json
import re
from pathlib import Path

from _helpers import K8S_ROLES
from _k8s_render import rendered_role_docs
from lib import prom_duration, yaml_fast
from lib.json_types import as_object

DASHBOARDS = K8S_ROLES / "observability" / "files" / "dashboards"
SECURITY = DASHBOARDS / "Security"

# The homelab-syslog Loki. Correct for the Deploys annotation, wrong for a Claude Code log panel.
LOKI_HOMELAB_UID = "bf4q19tuivta8e"

# The two boards whose log panels read Claude Code's own OTLP logs.
CLAUDE_BOARDS = frozenset(
    {
        "claude-code-usage-observability.json",
        "claude-code-pipeline-health-cost-by-host.json",
    }
)

KNOWN_CROWDSEC_BOARDS = frozenset(
    {
        "crowdsec-overview.json",
        "crowdsec-details-per-machine.json",
        "lapi-metrics.json",
    }
)

# `machine="..."`, `machine=~"..."`, `by (machine)` or a `{{machine}}` legend.
MACHINE_LABEL = re.compile(r"\bmachine\b")


def _panels(doc):
    """Every panel in a board, flattened through row children."""
    for panel in doc.get("panels", []):
        yield panel
        yield from panel.get("panels", [])


def _exprs(doc):
    for panel in _panels(doc):
        for target in panel.get("targets", []):
            if "expr" in target:
                yield target["expr"]


def _prometheus_exprs(doc):
    """PromQL only — the Deploys annotation and the log panels are LogQL."""
    return [e for e in _exprs(doc) if not e.lstrip().startswith("{job=")]


def exprs_naming_a_machine_label(board: Path) -> list[str]:
    doc = json.loads(board.read_text())
    named = [e for e in _prometheus_exprs(doc) if MACHINE_LABEL.search(e)]
    named += [
        v.get("query", {}).get("query", v.get("query", ""))
        if isinstance(v.get("query"), dict)
        else v.get("query", "")
        for v in doc.get("templating", {}).get("list", [])
        if MACHINE_LABEL.search(json.dumps(v))
    ]
    return named


def panels_reading_the_wrong_loki(board: Path) -> list[str]:
    doc = json.loads(board.read_text())
    wrong = []
    for panel in _panels(doc):
        sources = [panel.get("datasource")] + [
            t.get("datasource") for t in panel.get("targets", [])
        ]
        if any(
            isinstance(d, dict) and d.get("uid") == LOKI_HOMELAB_UID for d in sources
        ):
            wrong.append(panel.get("title", "<untitled>"))
    return wrong


def test_no_crowdsec_board_filters_on_a_machine_label():
    """The accepting half, against the real tree."""
    offenders = {
        b.name: exprs_naming_a_machine_label(b) for b in SECURITY.glob("*.json")
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def test_no_claude_code_log_panel_reads_the_homelab_loki():
    offenders = {
        name: panels_reading_the_wrong_loki(DASHBOARDS / "AI" / name)
        for name in CLAUDE_BOARDS
    }
    assert {k: v for k, v in offenders.items() if v} == {}


# A raw sum of the per-session cost counter drops each session once its series goes stale, and
# `increase()` misses each series' first sample. A panel that reads the counter therefore takes
# each series' peak in the range less its last value before it.
COST_PANELS = frozenset(
    {
        "Cost estimate (USD)",
        "Cost by model (USD, estimated)",
        "Cost by workflow (USD, estimated)",
        "Cost by node (USD, estimated)",
        "Top sessions by cost (USD, estimated)",
    }
)
EVENT_COST = "| event_name=`api_request` | unwrap cost_usd [$__range]"
COUNTER_RISE = (
    "max_over_time(claude_code_cost_usage_USD_total[$__range])",
    "last_over_time(claude_code_cost_usage_USD_total[8d] offset $__range)",
)


def shows_the_whole_range(panel: dict) -> bool:
    """Whether a cost panel's queries cover everything spent in the dashboard's time range.

    From Loki it must sum the api_request events. An instant Loki query answers with one table,
    and a bar gauge draws only that table's last row unless it shows all values. From
    Prometheus it must be an instant query of the counter's rise over the range.
    """
    targets = panel["targets"]
    if panel.get("datasource", {}).get("uid") == "prometheus":
        return all(
            t.get("instant") and all(part in t.get("expr", "") for part in COUNTER_RISE)
            for t in targets
        )
    return (
        panel.get("datasource", {}).get("uid") == "loki"
        and all(EVENT_COST in t.get("expr", "") for t in targets)
        and (
            panel.get("type") != "bargauge"
            or panel["options"]["reduceOptions"].get("values", False)
        )
    )


def cost_panels(board: Path) -> dict[str, bool]:
    """Each panel titled for cost, mapped to whether it shows the range's whole cost."""
    doc = json.loads(board.read_text())
    return {
        panel["title"]: shows_the_whole_range(panel)
        for panel in _panels(doc)
        if "cost" in panel.get("title", "").lower() and panel.get("targets")
    }


def test_every_claude_cost_panel_covers_the_whole_range_is_clean():
    panels = {}
    for name in CLAUDE_BOARDS:
        panels.update(cost_panels(DASHBOARDS / "AI" / name))
    assert COST_PANELS <= panels.keys()
    assert [title for title, whole in panels.items() if not whole] == []


def test_a_cost_panel_showing_part_of_the_cost_is_flagged(tmp_path):
    board = tmp_path / "counter.json"
    board.write_text(
        json.dumps(
            {
                "panels": [
                    {
                        "title": "Cost by node (USD, estimated)",
                        "datasource": {"type": "prometheus", "uid": "prometheus"},
                        "targets": [
                            {"expr": "sum by (node) (claude_code_cost_usage_USD_total)"}
                        ],
                    },
                    {
                        "title": "Cost by model (USD, estimated)",
                        "type": "bargauge",
                        "datasource": {"type": "loki", "uid": "loki"},
                        "options": {"reduceOptions": {"values": False}},
                        "targets": [
                            {
                                "expr": f"sum by (model) (sum_over_time({{}} {EVENT_COST}))"
                            }
                        ],
                    },
                ]
            }
        )
    )
    assert cost_panels(board) == {
        "Cost by node (USD, estimated)": False,
        "Cost by model (USD, estimated)": False,
    }


def test_a_board_that_broke_each_rule_would_be_reported(tmp_path):
    """The rejecting half. Without it a rule that stopped matching still reads green."""
    planted = tmp_path / "planted.json"
    planted.write_text(
        json.dumps(
            {
                "annotations": {"list": []},
                "templating": {"list": []},
                "panels": [
                    {
                        "title": "row",
                        "panels": [
                            {
                                "title": "planted",
                                "datasource": {"uid": LOKI_HOMELAB_UID},
                                "targets": [
                                    {
                                        "expr": 'sum(cs_parser_hits_total{machine="$machine"})'
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
    )
    assert exprs_naming_a_machine_label(planted)
    assert panels_reading_the_wrong_loki(planted) == ["planted"]


# A step-wide window, in either of Grafana's spellings.
STEP_WINDOW = re.compile(r"\[\$(?:__interval|\{__interval\})\]")


@functools.cache
def scrape_interval_s() -> float:
    """The `timeInterval` every Prometheus data source states, in seconds.

    A source without one steps at Grafana's 15s, so its rate panels draw empty.
    """
    [text] = [
        doc["data"]["datasources.yaml"]
        for _role, _template, doc in rendered_role_docs("observability")
        if doc.get("kind") == "ConfigMap"
        and doc["metadata"]["name"] == "grafana-provisioning"
    ]
    doc: dict = as_object(yaml_fast.safe_load(text), "datasources.yaml")
    [interval] = {
        source["jsonData"]["timeInterval"]
        for source in doc["datasources"]
        if source["type"] == "prometheus"
    }
    seconds = prom_duration.seconds(interval)
    assert seconds, f"not a Prometheus duration: {interval!r}"
    return seconds


def step_window_panels(board: Path) -> dict[str, float]:
    """Each panel with a PromQL `[$__interval]` window, mapped to its minimum step in seconds.

    A panel with no readable `interval` maps to 0. The data source type decides what is PromQL,
    because a LogQL query has the same window.
    """
    minimums = {}
    for panel in _panels(json.loads(board.read_text())):
        for target in panel.get("targets", []):
            source = target.get("datasource") or panel.get("datasource") or {}
            if source.get("type") == "prometheus" and STEP_WINDOW.search(
                target.get("expr", "")
            ):
                minimum = prom_duration.seconds(panel.get("interval") or "") or 0
                title = panel.get("title", "<untitled>")
                minimums[title] = min(minimum, minimums.get(title, minimum))
    return minimums


def step_windows_under_two_scrapes(board: Path) -> list[str]:
    """Titles of the panels whose `[$__interval]` window can hold fewer than two samples."""
    needed = 2 * scrape_interval_s()
    return [t for t, minimum in step_window_panels(board).items() if minimum < needed]


def test_every_step_window_holds_two_scrapes_is_clean():
    windows = {b.name: step_window_panels(b) for b in DASHBOARDS.rglob("*.json")}
    assert {name for name, panels in windows.items() if panels} >= {
        "crowdsec-overview.json",
    }
    offenders = {
        b.name: step_windows_under_two_scrapes(b) for b in DASHBOARDS.rglob("*.json")
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def test_a_step_window_of_one_scrape_is_flagged(tmp_path):
    def panel(title, source, interval=None):
        window = "increase(cs_parser_hits_total[$__interval])"
        return {
            "title": title,
            "datasource": {"type": source},
            "targets": [{"expr": window}],
        } | ({"interval": interval} if interval else {})

    board = tmp_path / "steps.json"
    board.write_text(
        json.dumps(
            {
                "panels": [
                    panel("one scrape", "prometheus", "1m"),
                    panel("no minimum", "prometheus"),
                    panel("four scrapes", "prometheus", "4m"),
                    panel("a log count", "loki"),
                ]
            }
        )
    )
    assert step_windows_under_two_scrapes(board) == ["one scrape", "no minimum"]


# `@ end()` pins a window to the range's end, so every step reads the same one.
_PINNED_RANGE = re.compile(r"\[\$__range\]\s*@\s*end\(\)")


def range_windows(board: Path) -> dict[str, bool]:
    """Each panel whose `$__range` moves with the step, mapped to whether it is asked once."""
    asked_once = {}
    for panel in _panels(json.loads(board.read_text())):
        for target in panel.get("targets", []):
            if "$__range" in _PINNED_RANGE.sub("", target.get("expr", "")):
                once = bool(target.get("instant")) or (
                    target.get("queryType") == "instant"
                )
                title = panel.get("title", "<untitled>")
                asked_once[title] = once and asked_once.get(title, True)
    return asked_once


def test_every_range_window_is_asked_once_is_clean():
    windows = {b.name: range_windows(b) for b in DASHBOARDS.rglob("*.json")}
    assert windows["landings.json"].keys() >= {
        "Landings by verdict",
        "Landings by cause",
    }
    offenders = {
        name: [title for title, once in panels.items() if not once]
        for name, panels in windows.items()
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def test_a_range_window_asked_at_every_step_is_flagged(tmp_path):
    count = 'sum(count_over_time({job="syslog"} [$__range]))'
    board = tmp_path / "range.json"
    board.write_text(
        json.dumps(
            {
                "panels": [
                    {"title": "every step", "targets": [{"expr": count}]},
                    {
                        "title": "one of two",
                        "targets": [
                            {"expr": count, "queryType": "instant"},
                            {"expr": count, "queryType": "range"},
                        ],
                    },
                    {"title": "once", "targets": [{"expr": count, "instant": True}]},
                    {
                        "title": "pinned to the end",
                        "targets": [{"expr": "changes(up[$__range] @ end()) > 0"}],
                    },
                ]
            }
        )
    )
    assert range_windows(board) == {
        "every step": False,
        "one of two": False,
        "once": True,
    }


def test_the_boards_the_rules_read_are_all_still_there():
    """Non-vacuity. Every rule above walks a glob or a name set, and both can go empty."""
    assert {b.name for b in SECURITY.glob("*.json")} >= KNOWN_CROWDSEC_BOARDS
    for name in CLAUDE_BOARDS:
        assert (DASHBOARDS / "AI" / name).is_file(), name
    # And the boards genuinely carry PromQL to inspect, so the filters above run on something.
    total = sum(
        len(_prometheus_exprs(json.loads(b.read_text())))
        for b in SECURITY.glob("*.json")
    )
    assert total >= 20, total

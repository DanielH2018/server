#!/usr/bin/env python3
"""A ported dashboard querying labels this cluster never exports renders "No data" forever.

Two ports drifted from what the cluster actually emits, and neither failure is visible from a
green deploy — Grafana provisions the board, the panels build a query, and the query matches
nothing.

  Security/  The four CrowdSec boards came from an upstream that labels each agent `machine`.
             This cluster's Prometheus labels the node-agent DaemonSet `node`
             (`job_name: crowdsec-node-agents` in observability/templates/config/prometheus.yml.j2) and
             labels the central LAPI pod with neither. It also acquires from FILES and appsec
             only (crowdsec/templates/config/node-agent-acquis.yaml.j2, builder_lib/config.py), so the
             journald, syslog and CloudWatch acquisition counters can never exist.
             `node` is not CrowdSec's own label either: alloy's DaemonSet carries it, so a
             selector naming `node` alone answers with alloy's series alongside CrowdSec's --
             a WRONG answer rather than an empty one, which no dead-panel audit can see.
  AI/        The OTEL collector ships Claude Code logs to the stack-native Loki
             (`endpoint: http://loki:3100/otlp`, observability/templates/config/otel-collector.yaml.j2), which
             Grafana provisions as uid `loki`. The `loki-homelab` uid holds the fleet's syslog —
             the Deploys ANNOTATION belongs there, and every log PANEL does not.

One more rule reads every board. A count over `[$__interval]` needs a panel minimum that holds
two scrapes, because `increase()` over one sample returns nothing.

Paired, per the repo's red-proof rule: each rule has one input it must accept and one it must
reject, plus a non-vacuity assertion, because all three rules walk a glob and an empty glob
passes an `all()`.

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
        "crowdsec-insight.json",
        "crowdsec-details-per-machine.json",
        "lapi-metrics.json",
    }
)

# Acquisition counters this deployment cannot emit.
UNEMITTED_METRICS = frozenset(
    {
        "cs_journalctlsource_hits_total",
        "cs_syslogsource_hits_total",
        "cs_cloudwatch_stream_hits_total",
    }
)

# `machine="..."`, `machine=~"..."`, `by (machine)` or a `{{machine}}` legend.
MACHINE_LABEL = re.compile(r"\bmachine\b")

# The job every per-node CrowdSec selector must pin alongside `node`.
NODE_AGENT_JOB = 'job="crowdsec-node-agents"'

# A `{...}` selector naming the node variable.
NODE_SELECTOR = re.compile(r"\{[^{}]*node=\"\$node\"[^{}]*\}")

# Prometheus scrapes the central LAPI as `job: crowdsec` with no `node` label.
LAPI_ONLY_METRICS = frozenset(
    {"cs_alerts", "cs_active_decisions", "cs_lapi_request_duration_seconds_bucket"}
)

# Metrics the node agents cannot emit, so pinning one to their job is a dead panel.
NOT_ON_THE_NODE_AGENTS = frozenset(
    {"cs_bucket_pour_seconds_bucket"} | LAPI_ONLY_METRICS
)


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


def exprs_naming_an_unemitted_metric(board: Path) -> list[str]:
    doc = json.loads(board.read_text())
    return [e for e in _prometheus_exprs(doc) if any(m in e for m in UNEMITTED_METRICS)]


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


def selectors_naming_node_without_its_job(board: Path) -> list[str]:
    """Every `node="$node"` selector that does not also pin the node-agent job."""
    doc = json.loads(board.read_text())
    queries = list(_prometheus_exprs(doc))
    for v in doc.get("templating", {}).get("list", []):
        q = v.get("query")
        queries.append(q["query"] if isinstance(q, dict) else q or "")
    return [
        m.group(0)
        for q in queries
        for m in NODE_SELECTOR.finditer(q)
        if NODE_AGENT_JOB not in m.group(0)
    ]


def test_every_node_selector_pins_the_crowdsec_node_agent_job():
    """Otherwise the panel silently mixes in alloy's series for the same node."""
    offenders = {
        b.name: selectors_naming_node_without_its_job(b)
        for b in SECURITY.glob("*.json")
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def lapi_metrics_filtered_by_node(board: Path) -> list[str]:
    doc = json.loads(board.read_text())
    return [
        e
        for e in _prometheus_exprs(doc)
        for m in LAPI_ONLY_METRICS
        if m + "{" in e and NODE_SELECTOR.search(e)
    ]


def test_no_board_filters_a_lapi_only_metric_by_node():
    offenders = {
        b.name: lapi_metrics_filtered_by_node(b) for b in SECURITY.glob("*.json")
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def engine_metrics_pinned_to_the_node_agents(board: Path) -> list[str]:
    """Every selector pinning a metric the node agents never emit to the node-agent job."""
    doc = json.loads(board.read_text())
    return [
        e
        for e in _prometheus_exprs(doc)
        for m in NOT_ON_THE_NODE_AGENTS
        if m + "{" in e and NODE_AGENT_JOB in e
    ]


def test_no_board_pins_an_engine_metric_to_the_node_agent_job():
    """The other half of the rule above: `node` scoping and job scoping fail the same panel."""
    offenders = {
        b.name: engine_metrics_pinned_to_the_node_agents(b)
        for b in SECURITY.glob("*.json")
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def test_no_crowdsec_board_reads_an_acquisition_metric_this_cluster_cannot_emit():
    offenders = {
        b.name: exprs_naming_an_unemitted_metric(b) for b in SECURITY.glob("*.json")
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def test_no_claude_code_log_panel_reads_the_homelab_loki():
    offenders = {
        name: panels_reading_the_wrong_loki(DASHBOARDS / "AI" / name)
        for name in CLAUDE_BOARDS
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def test_the_deploys_annotation_still_reads_the_homelab_loki():
    """The inverse of the rule above, and the reason it is scoped to panels.

    A blanket uid rewrite would repoint this annotation too, and the fleet's deploy markers
    live in the syslog Loki. Both boards would then annotate nothing.
    """
    for name in CLAUDE_BOARDS:
        doc = json.loads((DASHBOARDS / "AI" / name).read_text())
        annotations = doc["annotations"]["list"]
        assert annotations, name
        for a in annotations:
            assert a["datasource"]["uid"] == LOKI_HOMELAB_UID, (name, a.get("name"))


# A raw sum of the per-session cost counter drops each session once its series goes stale, and
# `increase()` misses each series' first sample.
COST_PANELS = frozenset(
    {
        "Cost estimate (USD)",
        "Cost by model (USD, estimated)",
        "Cost by entrypoint (USD, estimated)",
        "Cost by node (USD, estimated)",
        "Top sessions by cost (USD, estimated)",
    }
)
EVENT_COST = "| event_name=`api_request` | unwrap cost_usd [$__range]"


def cost_panels(board: Path) -> dict[str, bool]:
    """Each panel titled for cost, mapped to whether it shows the range's whole cost.

    It must sum the api_request events. An instant Loki query answers with one table, and a bar
    gauge draws only that table's last row unless it shows all values.
    """
    doc = json.loads(board.read_text())
    return {
        panel["title"]: panel.get("datasource", {}).get("uid") == "loki"
        and all(EVENT_COST in t.get("expr", "") for t in panel["targets"])
        and (
            panel.get("type") != "bargauge"
            or panel["options"]["reduceOptions"].get("values", False)
        )
        for panel in _panels(doc)
        if "cost" in panel.get("title", "").lower() and panel.get("targets")
    }


def test_every_claude_cost_panel_sums_api_request_events_is_clean():
    panels = {}
    for name in CLAUDE_BOARDS:
        panels.update(cost_panels(DASHBOARDS / "AI" / name))
    assert COST_PANELS <= panels.keys()
    assert [title for title, sums_events in panels.items() if not sums_events] == []


def test_a_cost_panel_showing_part_of_the_cost_is_flagged(tmp_path):
    board = tmp_path / "counter.json"
    board.write_text(
        json.dumps(
            {
                "panels": [
                    {
                        "title": "Cost by node (USD, estimated)",
                        "datasource": {"type": "prometheus", "uid": "EGdsQqhVk"},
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
                                        "expr": 'sum(cs_journalctlsource_hits_total{machine="$machine"})'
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
    assert exprs_naming_an_unemitted_metric(planted)
    assert panels_reading_the_wrong_loki(planted) == ["planted"]

    unscoped = tmp_path / "unscoped.json"
    unscoped.write_text(
        json.dumps(
            {
                "annotations": {"list": []},
                "templating": {"list": []},
                "panels": [
                    {
                        "title": "planted",
                        "targets": [
                            {"expr": 'process_resident_memory_bytes{node="$node"}'}
                        ],
                    }
                ],
            }
        )
    )
    assert selectors_naming_node_without_its_job(unscoped) == ['{node="$node"}']

    lapi = tmp_path / "lapi.json"
    lapi.write_text(
        json.dumps(
            {
                "annotations": {"list": []},
                "templating": {"list": []},
                "panels": [
                    {
                        "title": "planted",
                        "targets": [{"expr": 'cs_alerts{node="$node"}'}],
                    }
                ],
            }
        )
    )
    assert lapi_metrics_filtered_by_node(lapi) == ['cs_alerts{node="$node"}']

    pour = tmp_path / "pour.json"
    pour_expr = (
        'cs_bucket_pour_seconds_bucket{job="crowdsec-node-agents", node="$node", '
        'type="$datasource_type", source="$source"}'
    )
    pour.write_text(
        json.dumps(
            {
                "annotations": {"list": []},
                "templating": {"list": []},
                "panels": [{"title": "planted", "targets": [{"expr": pour_expr}]}],
            }
        )
    )
    assert engine_metrics_pinned_to_the_node_agents(pour) == [pour_expr]


# A panel counting `up` targets must be a ratio with no threshold above 1: a raw count against a
# fleet-size constant reads red on a healthy fleet.


# Deliberately narrow: `Total raw lines` carries `... or up{...} * 0` only to zero-fill.
UP_COUNT = re.compile(r"\b(?:sum|count)\s*\(\s*up\{")


def up_count_panels_gated_on_a_fleet_size_constant(board: Path) -> list[str]:
    """Titles of stat panels that count `up` targets and gate green on a constant > 1."""
    flagged = []
    for panel in _panels(json.loads(board.read_text())):
        exprs = [t["expr"] for t in panel.get("targets", []) if "expr" in t]
        if not any(UP_COUNT.search(e) for e in exprs):
            continue
        steps = (
            panel.get("fieldConfig", {})
            .get("defaults", {})
            .get("thresholds", {})
            .get("steps", [])
        )
        values = [s["value"] for s in steps if s.get("value") is not None]
        if any(v > 1 for v in values):
            flagged.append(panel.get("title"))
    return flagged


def test_no_board_gates_an_up_count_tile_on_a_fleet_size_constant():
    for board in SECURITY.glob("*.json"):
        assert not up_count_panels_gated_on_a_fleet_size_constant(board), board.name


def test_a_tile_that_can_never_go_green_is_flagged(tmp_path):
    """The raw-count `Running Crowdsec` panel, and the ratio form."""

    def board(expr, steps):
        f = tmp_path / f"b{abs(hash((expr, str(steps))))}.json"
        f.write_text(
            json.dumps(
                {
                    "panels": [
                        {
                            "title": "Running Crowdsec",
                            "type": "stat",
                            "fieldConfig": {
                                "defaults": {"thresholds": {"steps": steps}}
                            },
                            "targets": [{"expr": expr}],
                        }
                    ]
                }
            )
        )
        return f

    upstream = board(
        'sum(up{job=~"crowdsec.*"})',
        [
            {"color": "red"},
            {"color": "red", "value": 10},
            {"color": "green", "value": 10},
        ],
    )
    assert up_count_panels_gated_on_a_fleet_size_constant(upstream) == [
        "Running Crowdsec"
    ]

    ratio = board(
        'sum(up{job=~"crowdsec.*"}) / count(up{job=~"crowdsec.*"})',
        [{"color": "red"}, {"color": "green", "value": 1}],
    )
    assert up_count_panels_gated_on_a_fleet_size_constant(ratio) == []


# A step-wide window, in either of Grafana's spellings.
STEP_WINDOW = re.compile(r"\[\$(?:__interval|\{__interval\})\]")


@functools.cache
def scrape_interval_s() -> float:
    """The Prometheus data source's `timeInterval`, in seconds."""
    [text] = [
        doc["data"]["datasources.yaml"]
        for _role, _template, doc in rendered_role_docs("observability")
        if doc.get("kind") == "ConfigMap"
        and doc["metadata"]["name"] == "grafana-provisioning"
    ]
    doc: dict = as_object(yaml_fast.safe_load(text), "datasources.yaml")
    [interval] = [
        source["jsonData"]["timeInterval"]
        for source in doc["datasources"]
        if source["type"] == "prometheus" and "timeInterval" in source["jsonData"]
    ]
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
        "crowdsec-details-per-machine.json",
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
    assert total >= 40, total
    # The per-node boards must carry node selectors.
    scoped = sum(
        len(NODE_SELECTOR.findall(e))
        for b in SECURITY.glob("*.json")
        for e in _prometheus_exprs(json.loads(b.read_text()))
    )
    assert scoped >= 15, scoped
    # And the metric the not-on-the-node-agents rule reads is still on a board, so that rule is not a no-op.
    named = {
        m
        for b in SECURITY.glob("*.json")
        for e in _prometheus_exprs(json.loads(b.read_text()))
        for m in NOT_ON_THE_NODE_AGENTS
        if m + "{" in e
    }
    assert "cs_bucket_pour_seconds_bucket" in named, named
    # And a board still carries an `up`-counting tile, so the ratio rule reads something.
    up_tiles = {
        panel.get("title")
        for b in SECURITY.glob("*.json")
        for panel in _panels(json.loads(b.read_text()))
        if any(UP_COUNT.search(t.get("expr", "")) for t in panel.get("targets", []))
    }
    assert "CrowdSec agents up (ratio)" in up_tiles, up_tiles

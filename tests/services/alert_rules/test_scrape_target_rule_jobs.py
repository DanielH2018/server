"""Every scrape job has one owner in the rules, and the thresholds equal the retired checks'.

`files/rules/scrape-targets.yaml` maps each scrape job to the service its alerts carry, in
`homelab:scrape_job_service:info`. The first half of this module holds that table to the
rendered scrape config: every job is on exactly one line, so the "unmapped" fallback pages a
job nobody mapped and is never where a job lives.

The second half holds the numbers `log-pipeline.yaml` and `scrape-targets.yaml` ported from
monitor-bridge's two deleted checks. Cutover-a2 removed their env keys, so the literals below
are the record of what the bridge carried.

Run: uv run pytest tests/services/alert_rules/test_scrape_target_rule_jobs.py
"""

import pytest
from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from _scrape_jobs import job_rows, scrape_job_services, scrape_rules
from lib import yaml_fast
from lib.json_types import as_object

RULES = K8S_ROLES / "observability" / "files" / "rules"
# The jobs this module must find in the rule table, so a regex that matched nothing fails.
MUST_FIND = {
    "alertmanager": "observability",
    "blackbox-ingress": "blackbox-exporter",
    "loki-homelab": "loki-homelab",
}


def rendered_jobs() -> set[str]:
    """Every `job_name` in the rendered `prometheus.yml`."""
    docs: list[dict] = [
        as_object(doc, "prometheus.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("observability", "prometheus.yaml")
        )
        if doc
    ]
    [text] = [
        doc["data"]["prometheus.yml"]
        for doc in docs
        if "prometheus.yml" in (doc.get("data") or {})
    ]
    scrape: dict = as_object(yaml_fast.safe_load(text), "prometheus.yml")
    return {job["job_name"] for job in scrape["scrape_configs"]}


def job_problems(rows: list[tuple[str, str]], jobs: set[str]) -> list[str]:
    """Why the table misses or doubles a rendered job, or nothing."""
    listed = [job for job, _ in rows]
    return [
        *(f"{job}: no line names it" for job in sorted(jobs - set(listed))),
        *(
            f"{job}: more than one line names it"
            for job in sorted({j for j in listed if listed.count(j) > 1})
        ),
    ]


def test_every_rendered_scrape_job_is_on_exactly_one_line():
    assert job_problems(job_rows(scrape_rules()), rendered_jobs()) == []


def test_the_table_finds_the_jobs_the_plan_names_with_their_service():
    found = scrape_job_services()
    assert {job: found.get(job) for job in MUST_FIND} == MUST_FIND


def test_a_job_no_line_names_is_flagged():
    rows = job_rows(scrape_rules())
    assert job_problems(rows, rendered_jobs() | {"new-exporter"}) == [
        "new-exporter: no line names it"
    ]


def test_a_job_two_lines_name_is_flagged():
    rows = [*job_rows(scrape_rules()), ("alertmanager", "flux")]
    assert job_problems(rows, rendered_jobs()) == [
        "alertmanager: more than one line names it"
    ]


def rule_expr(stem: str, alert: str, service: str | None = None) -> str:
    """The expression of the one rule named `alert` (with `service`) in `stem`.yaml."""
    doc: dict = as_object(
        yaml_fast.safe_load((RULES / f"{stem}.yaml").read_text()), f"{stem}.yaml"
    )
    [group] = doc["groups"]
    [expr] = [
        r["expr"]
        for r in group["rules"]
        if r.get("alert") == alert and service in (None, r["labels"]["service"])
    ]
    return str(expr)


# The rules hold these values as literals, so the constants here are their only record.
# DECIDED: the 3000-entry threshold of LogShipperDroppingEntries and LokiDiscardingEntries came
# from the gap between churn and bursts, not from a streak: hourly churn tops out near 1,000
# entries, and the smallest genuine burst is about 6,000.
BRIDGE_TARGET_FLOORS = ("3", "1")  # CLUSTER_TARGETS_MIN, TARGETS_MIN
BRIDGE_SETTLE_HOLD_S = 1200 + 3600  # BOOT_SETTLE_S plus the 1h range
BRIDGE_BACKLOG_GRACE_S = 21600  # SHIPPER_BACKLOG_GRACE_S


def test_the_floors_equal_the_deleted_bridge_checks():
    expr = rule_expr("scrape-targets", "ScrapeTargetsMissing")
    for floor in BRIDGE_TARGET_FLOORS:
        assert f"< {floor}" in expr


@pytest.mark.parametrize(
    ("alert", "service", "literal"),
    [
        ("LogShipperDroppingEntries", None, "> 3000"),
        ("LokiDiscardingEntries", "loki-homelab", "> 3000"),
        ("OtelCollectorExportFailing", None, "> 0"),
        ("TempoBlocklistPollFailing", None, "> 0"),
        ("LogShipperDroppingEntries", None, "[1h]"),
        ("OtelCollectorExportFailing", None, "[15m]"),
        ("TempoBlocklistPollFailing", None, "[15m]"),
    ],
)
def test_a_rule_threshold_or_window_equals_the_deleted_bridge_check(
    alert, service, literal
):
    assert literal in rule_expr("log-pipeline", alert, service)


def test_the_boot_graces_equal_the_deleted_bridge_check():
    """The settle hold is BOOT_SETTLE_S plus the 1h range, and the backlog hold is its own."""
    client = rule_expr("log-pipeline", "LogShipperDroppingEntries")
    server = rule_expr("log-pipeline", "LokiDiscardingEntries", "loki-homelab")
    assert f"< {BRIDGE_SETTLE_HOLD_S})" in client
    assert f"< {BRIDGE_SETTLE_HOLD_S})" in server
    assert f"< {BRIDGE_BACKLOG_GRACE_S})" in server

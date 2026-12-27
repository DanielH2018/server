"""Every scrape job has one owner in the rules, and both target alerts read that owner.

`files/rules/scrape-targets.yaml` maps each scrape job to the service its alerts carry, in
`homelab:scrape_job_service:info`. This module holds that table to the rendered scrape
config: every job is on exactly one line, so the "unmapped" fallback pages a job nobody mapped
and is never where a job lives.

Run: uv run pytest tests/services/alert_rules/test_scrape_target_rule_jobs.py
"""

import pytest
from _k8s_render import render_role_template
from _scrape_jobs import MAPPING, job_rows, scrape_rules
from lib import yaml_fast
from lib.json_types import as_object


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


@pytest.mark.parametrize(
    ("extra_rows", "extra_jobs", "problem"),
    [
        ([], {"new-exporter"}, "new-exporter: no line names it"),
        # Two lines for one job make the rules' join fail for every target.
        (
            [("alertmanager", "flux")],
            set(),
            "alertmanager: more than one line names it",
        ),
    ],
    ids=["on-no-line", "on-two-lines"],
)
def test_a_job_not_on_exactly_one_line_is_flagged(extra_rows, extra_jobs, problem):
    rows = [*job_rows(scrape_rules()), *extra_rows]
    assert job_problems(rows, rendered_jobs() | extra_jobs) == [problem]


def test_the_flap_arm_mutes_and_maps_its_targets_as_scrape_target_down_does():
    """Everything after the condition is one text: the parked-game mute and the service join."""
    tails = {
        r["alert"]: str(r["expr"]).split(" unless on(job)", 1)[1]
        for r in scrape_rules()
        if r.get("alert") in ("ScrapeTargetDown", "ScrapeTargetFlapping")
    }
    assert MAPPING in tails["ScrapeTargetDown"]
    assert tails["ScrapeTargetFlapping"] == tails["ScrapeTargetDown"]

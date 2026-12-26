"""A dead blackbox_exporter pages once: `BlackboxExporterDown` inhibits `ScrapeTargetDown`.

M6 batch A3's Cutover-b makes `BlackboxExporterDown` live (critical, 5m) beside the
`ScrapeTargetDown` rule, which covers both blackbox jobs (warning, 10m). When the exporter
dies, every target's scrape in both jobs fails at once and both rules fire. The inhibit in
`alertmanager.yml.j2` keeps that to the one page. One dead target still pages through
`ScrapeTargetDown`, because `BlackboxExporterDown` fires only when every target reads 0.

This module evaluates the rendered `inhibit_rules` the way Alertmanager does, with the evaluator
`test_alertmanager_host_check_inhibit.py` uses. ADR-0026 records the decision.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_blackbox_inhibit.py
"""

from _scrape_jobs import scrape_job_services, scrape_rules
from test_alertmanager_host_check_inhibit import inhibited
from test_alertmanager_routing import ingress_set

SCRAPE_DOWN = "ScrapeTargetDown"
INGRESS_JOB = "blackbox-ingress"


def scrape_down_labels(job: str) -> dict[str, str]:
    """The labels `ScrapeTargetDown` adds for `job`: its rule's, and the job's mapped service."""
    [rule] = [r for r in scrape_rules() if r.get("alert") == SCRAPE_DOWN]
    return {**rule["labels"], "service": scrape_job_services()[job]}


def target_alert(
    job: str, instance: str = "https://homepage.local.example.com"
) -> dict:
    """The labels `ScrapeTargetDown` fires with for one dead target of `job`."""
    return {
        "alertname": SCRAPE_DOWN,
        "job": job,
        "instance": instance,
        **scrape_down_labels(job),
    }


def exporter_alert() -> dict:
    """The labels `BlackboxExporterDown` fires with: its rule's labels, no `job` or `instance`."""
    return ingress_set("BlackboxExporterDown")


def test_a_dead_exporter_holds_the_scrape_target_page_for_every_probe_job():
    # test_scrape_target_rule_jobs.py holds the mapped jobs to the ones prometheus.yml renders.
    services = scrape_job_services()
    probe_jobs = {job for job in services if services[job] == services[INGRESS_JOB]}
    assert {INGRESS_JOB, "blackbox-extra"} <= probe_jobs
    for job in probe_jobs:
        alert = target_alert(job)
        escalated = {
            **alert,
            "alertname": "WarningUnresolved",
            "escalated_from": SCRAPE_DOWN,
        }
        assert inhibited(alert, [exporter_alert()]), job
        assert inhibited(escalated, [exporter_alert()]), job


def test_another_jobs_scrape_target_page_is_not_held():
    # RED if the target matchers drop `job`: a dead node exporter would be silenced too.
    for job in ("node", "prometheus"):
        assert not inhibited(target_alert(job), [exporter_alert()])


def test_the_exporter_alert_holds_no_other_alert_of_the_job():
    other = {**target_alert(INGRESS_JOB), "alertname": "IngressProbesMissing"}
    assert not inhibited(other, [exporter_alert()])

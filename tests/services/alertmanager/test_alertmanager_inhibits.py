"""One outage pages once: each inhibit holds the duplicate of its source alert, and nothing else.

- `AutofixBridgeDown`, `BlackboxExporterDown` and `FluxControllerDown` read the same failed scrape
  as `ScrapeTargetDown`, so each holds that warning for its own jobs (ADR-0026).
- `B2Unreachable` holds the two classes of `LonghornBackupHealthFailed` that a B2 refusal turns
  red, `errored-backups` and `failed-jobs`. Its other classes still page.
- `homelab-claude-triage-poll.service` pages through its own OnFailure hook, and its
  `SystemdUnitsFailed` then carries `paged_by`. That alert holds `ClaudeTriagePollNotReporting` on
  the same origin. A stopped timer fails no unit, so the staleness alert still pages it.

The table runs the rendered `inhibit_rules` through the evaluator in
`test_alertmanager_host_check_inhibit.py`, which holds the `HostCheckOverdue` inhibit. Alertmanager
inhibits before it routes, so a shadow source would mute the only page: `fired` reads live rules
alone.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_inhibits.py
"""

import pytest
from _scrape_jobs import scrape_job_services
from test_alertmanager_host_check_inhibit import inhibited
from test_alertmanager_routing import STAND_IN_SERVICE, rule_sets


def fired(file: str, key: str, **series: str) -> dict[str, str]:
    """The labels rule `key` (`<alert>/<service>`) of `file` fires with for `series`."""
    return {**rule_sets(file)[key], **series}


def target_down(job: str, instance: str = "x:1", **labels: str) -> dict[str, str]:
    """The labels `ScrapeTargetDown` fires with for one dead target of `job`."""
    return fired(
        "scrape-targets.yaml",
        f"ScrapeTargetDown/{STAND_IN_SERVICE}",
        service=scrape_job_services()[job],
        job=job,
        instance=instance,
        **labels,
    )


def unit_failed(unit: str, **labels: str) -> dict[str, str]:
    return fired(
        "host-checks.yaml",
        "SystemdUnitsFailed/daniel-box",
        check="systemd-units",
        unit=unit,
        origin="daniel-box",
        **labels,
    )


AUTOFIX = fired("pods.yaml", "AutofixBridgeDown/autofix-bridge", job="autofix-bridge")
# A `max()` over every target, so it carries neither `job` nor `instance`.
BLACKBOX = fired("ingress-probes.yaml", "BlackboxExporterDown/blackbox-exporter")
FLUX = fired(
    "flux.yaml", "FluxControllerDown/flux", job="flux", instance="10.42.1.207:8080"
)
B2 = fired("bridge-exporter.yaml", "B2Unreachable/b2")


def backup_red(detail: str) -> dict[str, str]:
    return fired(
        "host-checks.yaml", "LonghornBackupHealthFailed/daniel-box", detail=detail
    )


POLL_UNIT = "homelab-claude-triage-poll.service"
POLL_STALE = fired(
    "host-checks.yaml",
    "ClaudeTriagePollNotReporting/daniel-box",
    check="claude-triage-poll",
    origin="daniel-box",
)
ESCALATED = {"alertname": "WarningUnresolved", "escalated_from": "ScrapeTargetDown"}

HELD = {
    "b2-errored-backups": (B2, backup_red("errored-backups")),
    "b2-failed-jobs": (B2, backup_red("failed-jobs")),
    "autofix-own-target": (AUTOFIX, target_down("autofix-bridge")),
    "blackbox-ingress": (BLACKBOX, target_down("blackbox-ingress")),
    "blackbox-extra": (BLACKBOX, target_down("blackbox-extra")),
    "blackbox-ingress-escalated": (
        BLACKBOX,
        {**target_down("blackbox-ingress"), **ESCALATED},
    ),
    "blackbox-extra-escalated": (
        BLACKBOX,
        {**target_down("blackbox-extra"), **ESCALATED},
    ),
    "flux-own-controller": (FLUX, target_down("flux", FLUX["instance"])),
    "poll-failure-its-hook-paged": (
        unit_failed(POLL_UNIT, paged_by="homelab-alert"),
        POLL_STALE,
    ),
}
STILL_PAGES = {
    **{
        f"b2-not-{detail}": (B2, backup_red(detail))
        for detail in ("targets", "freshness", "restore-drill")
    },
    "autofix-not-node": (AUTOFIX, target_down("node")),
    "autofix-not-kube-state-metrics": (AUTOFIX, target_down("kube-state-metrics")),
    "autofix-not-monitor-bridge": (AUTOFIX, target_down("monitor-bridge")),
    "autofix-not-its-flap-alert": (
        AUTOFIX,
        target_down("autofix-bridge", alertname="ScrapeTargetFlapping"),
    ),
    "blackbox-not-node": (BLACKBOX, target_down("node")),
    "blackbox-not-prometheus": (BLACKBOX, target_down("prometheus")),
    "blackbox-not-missing-probes": (
        BLACKBOX,
        target_down("blackbox-ingress", alertname="IngressProbesMissing"),
    ),
    "flux-not-another-controller": (FLUX, target_down("flux", "10.42.1.206:8080")),
    "poll-failure-no-hook-paged": (unit_failed(POLL_UNIT), POLL_STALE),
    "another-unit-its-hook-paged": (
        unit_failed("homelab-claude-memory-sync.service", paged_by="homelab-alert"),
        POLL_STALE,
    ),
}


@pytest.mark.parametrize("name", [*HELD, *STILL_PAGES])
def test_each_inhibit_holds_only_its_own_duplicate(name: str):
    source, target = {**HELD, **STILL_PAGES}[name]
    assert inhibited(target, [source]) == (name in HELD)


def test_the_blackbox_rows_name_every_job_that_scrapes_the_exporter():
    services = scrape_job_services()
    exporter = services["blackbox-ingress"]
    assert {job for job in services if services[job] == exporter} == {
        "blackbox-ingress",
        "blackbox-extra",
    }

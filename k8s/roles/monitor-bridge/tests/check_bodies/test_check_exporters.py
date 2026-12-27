"""The exporter suppression: a dead node exporter skips the rows that read its series.

A metric read through a dead exporter returns an empty vector, which `host_packages` cannot tell
from a healthy one. `check.EXPORTER_DEPENDENT` maps each scrape job to the rows it feeds, and
`run_once` skips those rows while the job is down, so Scrape Targets is the single page.
"""

import re

import check
from _fake_sources import FakeExport, FakeSources, mk
from bridge.types import Check
from lib.repo_paths import REPO as _REPO


# A node-exporter job with no key suppresses nothing when its exporter dies. Derived from the
# scrape config, so a renamed job cannot leave a literal here naming a job nothing emits.
_PROM_SCRAPE_CONFIG = (
    _REPO / "k8s/roles/observability/templates/config/prometheus.yml.j2"
)
NODE_EXPORTER_PORT = "9100"


def _node_exporter_jobs():
    """Scrape job names whose target is node-exporter, identified by its port.

    Port rather than job name: `node` finds its targets by k8s SD on `app=node-exporter` while
    `node-pi` uses a static `<ip>:9100`, so the port is the only thing both spell out. Comments
    are stripped first, because a retirement note two blocks earlier mentions 9100.
    """
    body = "\n".join(
        line
        for line in _PROM_SCRAPE_CONFIG.read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    blocks = re.split(r"^\s*- job_name:\s*", body, flags=re.M)[1:]
    return {
        b.partition("\n")[0].strip()
        for b in blocks
        if NODE_EXPORTER_PORT in b.partition("\n")[2]
    }


# The `hosts` rules watch the Pis' exporters, so neither feeds a bridge row or has a key.
JOBS_WITH_NO_BRIDGE_DEPENDENTS = {"node-pi", "node-pi5"}


def test_every_node_exporter_job_is_mapped_in_exporter_dependent():
    """The reject half: adding a node-exporter host fails here until its job is placed."""
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Gates and hysteresis
    unmapped = (
        _node_exporter_jobs()
        - set(check.EXPORTER_DEPENDENT)
        - JOBS_WITH_NO_BRIDGE_DEPENDENTS
    )
    assert not unmapped, (
        f"node-exporter scrape job(s) {sorted(unmapped)} have no EXPORTER_DEPENDENT entry, so a "
        "dead exporter there suppresses nothing. Decide which checks that job's hosts feed and "
        "add it."
    )


def test_the_exempt_jobs_are_still_scraped_and_unmapped():
    assert JOBS_WITH_NO_BRIDGE_DEPENDENTS <= _node_exporter_jobs()
    assert not JOBS_WITH_NO_BRIDGE_DEPENDENTS & set(check.EXPORTER_DEPENDENT)


def _cycle(cfg, up_vector):
    """One cycle: `host_packages`, which sits under `node`, and `targets`, which sits under no job.

    The production EXPORTER_DEPENDENT map is left in place: this suite is about which jobs it
    skips, so stating a sentinel map would test the driver rather than the table.

    Returns (ran, exported): the names whose body ran, and {name: verdict}.
    """
    ran = []
    export = FakeExport()
    src = FakeSources(prom_vector=lambda q: up_vector if q == "up" else [])
    check.run_once(
        cfg,
        src,
        [
            Check("host_packages", mk(ran, "host_packages"), "prometheus"),
            Check("targets", mk(ran, "targets")),
        ],
        export=export,
    )
    return ran, export.verdicts


def test_a_dead_node_exporter_skips_its_dependents_and_scrape_targets_still_pages(
    cfg, capsys
):
    ran, exported = _cycle(cfg, [({"job": "node"}, 0.0), ({"job": "cadvisor"}, 1.0)])
    assert "host_packages" not in ran
    assert "targets" in ran
    # A skipped row exports 0 without running its body, and the cycle counts it as skipped.
    assert exported == {"host_packages": False, "targets": True}
    assert "CYCLE 1 up, 0 down, 1 skipped" in capsys.readouterr().out


def test_no_suppression_when_the_exporters_are_up(cfg):
    ran, _ = _cycle(cfg, [({"job": "node"}, 1.0)])
    assert ran == ["host_packages", "targets"]


def test_an_up_probe_that_fails_does_not_suppress(cfg):
    """If the `up` probe itself errors, fail toward alerting: run the checks, don't mask them."""

    def boom(q):
        raise RuntimeError("prom hiccup")

    ran = []
    check.run_once(
        cfg,
        FakeSources(prom_vector=boom),
        [Check("host_packages", mk(ran, "host_packages"), "prometheus")],
    )
    assert ran == ["host_packages"]

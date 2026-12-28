"""The `blackbox-ingress` scrape job probes every ingress tile, built from `containers_list`.

observability's `prometheus.yml.j2` renders one target per tile the `ingress_probe_targets`
filter yields (ADR-0026).
These guards render the job from the real inventory, with an entry added or changed where the
question is what moves, so each states what Prometheus would receive.

The named members are `homepage`, behind SSO, and `authelia`, the home-critical entry whose
hostname differs from its name.

Run: uv run pytest tests/services/scraping/test_blackbox_ingress_targets.py
"""

import copy

from _k8s_render import host_context, render_role_template
from _prometheus_jobs import job_targets
from renderer.template_filters.ingress_probes import ingress_probe_targets
from lib import yaml_fast
from lib.json_types import as_object
from renderer.template_filters.service_tier import in_service_tier

JOB = "blackbox-ingress"
REQUIRED_SERVICES = frozenset({"homepage", "authelia"})
_NEW = {"name": "newsvc", "hostname": "newsvc", "port": 8080}


def tile_url(hostname: str, domain: str) -> str:
    """The URL a target probes: the entry's ingress name on the LAN domain."""
    return f"https://{hostname}.local.{domain}"


def _entries() -> list[dict]:
    return copy.deepcopy(host_context()["services"])


def test_every_routed_entry_is_probed_unless_it_opts_out():
    """Reads the entries, not the filter, so a filter that drops one fails."""
    ctx = host_context()
    expected = {
        tile_url(entry["hostname"], ctx["domain"]): entry["name"]
        for entry in ctx["services"]
        if entry.get("hostname") and entry.get("probe") is not False
    }
    assert REQUIRED_SERVICES <= set(expected.values())
    probed = {url: labels["service"] for url, labels in job_targets(JOB).items()}
    assert probed == expected


def test_each_targets_labels_follow_its_entry_sso_and_tier():
    ctx = host_context()
    cl = ctx["services"]
    targets = job_targets(JOB)
    for tile in ingress_probe_targets(cl):
        critical = not tile["behind_sso"] and in_service_tier(
            cl, tile["entry"], "home-critical"
        )
        assert targets[tile_url(tile["hostname"], ctx["domain"])] == {
            "service": tile["entry"],
            "module": "http_sso_302" if tile["behind_sso"] else "http_2xx",
            "page_tier": "critical" if critical else "warning",
        }, tile
    assert targets[tile_url("auth", ctx["domain"])]["page_tier"] == "critical"
    assert targets[tile_url("homepage", ctx["domain"])]["module"] == "http_sso_302"
    assert in_service_tier(cl, "zigbee2mqtt", "home-critical")
    assert targets[tile_url("zigbee2mqtt", ctx["domain"])]["page_tier"] == "warning"


def test_a_new_entry_gets_a_target_and_probe_false_removes_one():
    domain = host_context()["domain"]
    sso = {**_NEW, "auth_tier": "one_factor"}
    added = job_targets(JOB, [*_entries(), sso])
    assert added[tile_url("newsvc", domain)] == {
        "service": "newsvc",
        "module": "http_sso_302",
        "page_tier": "warning",
    }
    entries = _entries()
    next(e for e in entries if e["name"] == "homepage")["probe"] = False
    assert tile_url("homepage", domain) not in job_targets(JOB, entries)


def test_every_target_host_is_pinned_in_the_exporters_host_aliases():
    ctx = host_context()
    deployment: dict = as_object(
        yaml_fast.safe_load(
            render_role_template("blackbox-exporter", "deployment.yaml")
        ),
        "blackbox-exporter deployment.yaml",
    )
    aliased = {
        name
        for alias in deployment["spec"]["template"]["spec"]["hostAliases"]
        if alias["ip"] == ctx["k3s_metallb_ingress_vip"]
        for name in alias["hostnames"]
    }
    hosts = {target.removeprefix("https://") for target in job_targets(JOB)}
    assert len(hosts) >= 26
    assert hosts <= aliased, sorted(hosts - aliased)

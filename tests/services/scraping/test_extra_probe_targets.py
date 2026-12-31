"""observability's `blackbox-extra` scrape job probes each hand-written target.

The guards render the job from the real inventory and hold its addresses, modules and tiers to
the literals here. The ical-proxy target is `/health`, not `/calendar1.ics`, because `/health`
also fails on a stale feed.

Run: uv run pytest tests/services/scraping/test_extra_probe_targets.py
"""

from _helpers import K8S_ROLES
from _k8s_render import host_context, render_role_template
from _prometheus_jobs import job_targets
from lib import yaml_fast
from lib.json_types import as_object
from renderer.template_filters.service_tier import in_service_tier

BLACKBOX = K8S_ROLES / "blackbox-exporter"
EXTRA_JOB = "blackbox-extra"

# The substring is the port or path the deleted tile named.
PROBES = {
    ("email-to-rss", "http_2xx"): "/admin/login",
    ("ical-proxy", "http_2xx"): ":5000/health",
    ("livesync", "http_401"): "livesync.local.",
    ("homelab-mcp", "http_body_ok"): "mcp.local.",
    ("traefik", "http_body_OK"): "/.well-known/traefik-edge-selfcheck",
    ("pihole", "dns_a_homepage"): ":53",
    ("mosquitto", "tcp_connect"): ":1883",
    ("jellyfin", "tcp_connect"): ":8096",
    ("zigbee2mqtt", "tcp_connect"): ":6638",
    ("nut", "tcp_connect"): ":3493",
    ("airflow", "http_2xx"): ":8974/health",
    # Added after the cutover, with no Kuma tile: the 401 proves the app refuses an anonymous
    # call, and the 2xx that the app still holds Authelia's signing keys.
    ("vault-mcp", "http_401"): "vault-mcp.local.",
    ("vault-mcp", "http_2xx"): "/health/jwks",
}
TIERED_PROBES = {"mosquitto", "pihole"}
KEYWORDS = {"http_body_ok": "ok", "http_body_OK": "OK"}


def extra_probes() -> list[tuple[str, str, str, str]]:
    """The `blackbox-extra` targets as (service, module, address, page_tier)."""
    return [
        (labels["service"], labels["module"], address, labels["page_tier"])
        for address, labels in job_targets(EXTRA_JOB).items()
    ]


def probe_by_service() -> dict[str, tuple[str, str, str]]:
    """The `blackbox-extra` targets of a service with one: service -> (module, address, page_tier)."""
    return {
        service: (module, address, tier)
        for service, module, address, tier in extra_probes()
    }


def test_each_probe_target_matches_the_tile_it_replaces():
    probes = {(s, m): address for s, m, address, _tier in extra_probes()}
    assert len(probes) == len(extra_probes())
    assert probes.keys() == PROBES.keys()
    for key, fragment in PROBES.items():
        assert fragment in probes[key], key
    for module, keyword in KEYWORDS.items():
        assert module in {m for _s, m in probes}, keyword


def test_the_home_critical_tiles_are_the_critical_tier():
    box = host_context()["services"]
    expected = {"traefik"} | {
        service
        for service in TIERED_PROBES
        if in_service_tier(box, service, "home-critical")
    }
    assert {s for s, _m, _a, tier in extra_probes() if tier == "critical"} == expected
    assert "traefik" in expected


def test_jellyfins_probe_failure_fails_a_deploy_that_changes_it():
    """A warning-tier probe reaches the soak only through `verify`; the critical ones need none."""
    labels = {t["service"]: t for t in job_targets(EXTRA_JOB).values()}
    assert labels["jellyfin"]["verify"] == "true"


def test_the_edge_all_clear_host_is_pinned_by_the_exporter():
    """An unrouted name resolves nowhere unless the probing pod pins it."""
    doc: dict = as_object(
        yaml_fast.safe_load(
            render_role_template("blackbox-exporter", "deployment.yaml")
        ),
        "blackbox-exporter deployment.yaml",
    )
    pinned = [
        name
        for alias in doc["spec"]["template"]["spec"].get("hostAliases") or []
        for name in alias.get("hostnames", [])
        if name.startswith("edge-selfcheck.local.")
    ]
    assert len(pinned) == 1, pinned
    assert probe_by_service()["traefik"][1].startswith(f"https://{pinned[0]}/")


def test_every_module_a_target_names_is_in_blackbox_yml():
    config: dict = as_object(
        yaml_fast.safe_load((BLACKBOX / "files" / "blackbox.yml").read_text()),
        "blackbox.yml",
    )
    used = {labels["module"] for labels in job_targets(EXTRA_JOB).values()}
    assert used <= config["modules"].keys(), sorted(used - config["modules"].keys())
    for module, keyword in KEYWORDS.items():
        regexp = config["modules"][module]["http"]["fail_if_body_not_matches_regexp"]
        assert regexp == [keyword], module

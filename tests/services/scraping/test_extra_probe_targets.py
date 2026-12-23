"""observability's `blackbox-extra` scrape job probes each hand-written target.

The guards render the job from the real inventory and hold its addresses, modules and tiers to
the literals here. The ical-proxy target is `/health`, not `/calendar1.ics`, because `/health`
also fails on a stale feed.

The rejecting halves are `test_an_all_clear_pointed_at_an_app_route_is_flagged` and
`test_an_untiered_service_probe_leaves_the_critical_tier`. The named members are the Mosquitto
target and the keyword target that expects `OK`.

Run: uv run pytest tests/services/scraping/test_extra_probe_targets.py
"""

from _helpers import K8S_ROLES
from _k8s_render import host_context, render_role_template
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
    ("scrutiny", "http_2xx"): "/api/health",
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
EDGE_SELFCHECK_PATH = "/.well-known/traefik-edge-selfcheck"
KEYWORDS = {"http_body_ok": "ok", "http_body_OK": "OK"}


def rendered_jobs(
    box_containers: list[dict] | None = None,
) -> dict[str, dict]:
    """Every scrape job of the rendered `prometheus.yml`, by name.

    `box_containers` replaces the cluster's services.
    """
    overrides = None if box_containers is None else {"services": box_containers}
    text = render_role_template("observability", "prometheus.yaml", overrides)
    docs: list[dict] = [
        as_object(doc, "prometheus.yaml")
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    configmap = next(doc for doc in docs if doc.get("kind") == "ConfigMap")
    config: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["prometheus.yml"]), "prometheus.yml"
    )
    return {job["job_name"]: job for job in config["scrape_configs"]}


def targets(
    job: str,
    box_containers: list[dict] | None = None,
) -> dict[str, dict]:
    """A job's targets, each mapped to its labels."""
    return {
        target: item["labels"]
        for item in rendered_jobs(box_containers)[job]["static_configs"]
        for target in item["targets"]
    }


def extra_probes() -> list[tuple[str, str, str, str]]:
    """The `blackbox-extra` targets as (service, module, address, page_tier)."""
    return [
        (labels["service"], labels["module"], address, labels["page_tier"])
        for address, labels in targets(EXTRA_JOB).items()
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


def test_an_untiered_service_probe_leaves_the_critical_tier():
    # The tiered probes take their tier from the service entry's `tier`, not a literal;
    # untiering mosquitto must drop its target to the warning tier.
    box = host_context()["services"]
    untiered = [
        {k: v for k, v in entry.items() if k != "tier"}
        if entry.get("name") == "mosquitto"
        else entry
        for entry in box
    ]
    assert probe_by_service()["mosquitto"][2] == "critical"
    [tier] = [
        labels["page_tier"]
        for labels in targets(EXTRA_JOB, box_containers=untiered).values()
        if labels["service"] == "mosquitto"
    ]
    assert tier == "warning"


def all_clear_is_app_coupled(address: str) -> bool:
    """True when the edge all-clear probes anything but Traefik's own self-check route."""
    return EDGE_SELFCHECK_PATH not in address


def test_an_all_clear_on_the_edge_selfcheck_path_is_clean():
    assert not all_clear_is_app_coupled(
        "https://edge-selfcheck.local.example.com" + EDGE_SELFCHECK_PATH
    )


def test_an_all_clear_pointed_at_an_app_route_is_flagged():
    assert all_clear_is_app_coupled("https://mcp.local.example.com/health")


def test_the_edge_all_clear_probes_the_selfcheck_route_and_checks_the_body():
    # A status code alone reads green through a total-404 edge, so the body is checked.
    module, address, _tier = probe_by_service()["traefik"]
    assert not all_clear_is_app_coupled(address), address
    assert module == "http_body_OK"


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
    used = {labels["module"] for labels in targets(EXTRA_JOB).values()}
    assert used <= config["modules"].keys(), sorted(used - config["modules"].keys())
    for module, keyword in KEYWORDS.items():
        regexp = config["modules"][module]["http"]["fail_if_body_not_matches_regexp"]
        assert regexp == [keyword], module


def test_the_rendered_configmap_names_the_lan_domain_in_the_dns_module():
    domain = host_context()["domain"]
    rendered = render_role_template("blackbox-exporter", "configmap.yaml")
    configmap: dict = as_object(yaml_fast.safe_load(rendered), "configmap.yaml")
    modules_text = configmap["data"]["blackbox.yml"]
    config: dict = as_object(yaml_fast.safe_load(modules_text), "blackbox.yml")
    assert "__DOMAIN__" not in modules_text
    assert (
        config["modules"]["dns_a_homepage"]["dns"]["query_name"]
        == f"homepage.local.{domain}"
    )

"""Tests for scripts/docs/catalog_lib/route_facts.py.

Run: uv run pytest scripts/docs/tests/test_route_facts.py
"""

import shutil

from docs.catalog_lib import route_facts as rf
from lib.k8s_roles import k8s_entries
from lib.repo_paths import K8S_ROLES


def test_route_cell_names_the_public_name_first(tmp_path):
    """It is the one that works from anywhere, so it is the one to reach for."""
    assert (
        rf.route_cell("sonarr", rf.PUBLIC, page=True)
        == "sonarr.<domain> · sonarr.local.<domain>"
    )


def test_route_cell_for_a_lan_only_service_says_so(tmp_path):
    assert (
        rf.route_cell("crowdsec", rf.LAN, page=True)
        == "crowdsec.local.<domain> (LAN only)"
    )


def test_a_route_without_a_page_names_no_hostname_to_link(tmp_path):
    cell = rf.route_cell("loki-homelab", rf.LAN, page=False)
    assert cell == "no browser page (LAN only)"
    assert rf.linkify_fqdns(cell) == cell


def test_linkify_wraps_each_placeholder_with_its_own_host(tmp_path):
    out = rf.linkify_fqdns(rf.route_cell("sonarr", rf.PUBLIC, page=True))
    assert 'data-host="sonarr"' in out
    assert 'data-host="sonarr.local"' in out


def test_linkify_keeps_the_placeholder_as_the_visible_text(tmp_path):
    """A page read outside the docs site has no JavaScript to resolve the span."""
    assert "sonarr.local.&lt;domain&gt;" in rf.linkify_fqdns("sonarr.local.<domain>")


def test_linkify_leaves_ordinary_prose_alone(tmp_path):
    text = "The Cloudflare wildcard resolves any name, so DNS is not the guard."
    assert rf.linkify_fqdns(text) == text


def test_linkify_does_not_match_a_bare_domain_placeholder(tmp_path):
    """`<domain>` with no host in front of it is prose, not an FQDN."""
    assert rf.linkify_fqdns("`domain` is plain text") == "`domain` is plain text"


_DOORS_ONLY = """\
from renderer.builders import edge


def manifests(ctx):
    return {
        "ingressroute.yaml": [edge.monitoring_route(ctx, "/api/")],
        "service.yaml": [edge.default_service(ctx)],
    }
"""


def test_a_builder_roles_route_is_read_from_what_its_builder_writes(tmp_path):
    """The entry earns the shared route either way, so only the render tells the two apart."""
    entry = k8s_entries()["karma"]
    live = K8S_ROLES / "karma"
    assert rf.has_page(live, entry)
    assert rf.reachability(live, entry) == rf.PUBLIC

    doors = shutil.copytree(live, tmp_path / "karma")
    (doors / "builder.py").write_text(_DOORS_ONLY)
    assert not rf.has_page(doors, entry)
    assert rf.reachability(doors, entry) == rf.LAN


def test_a_builder_roles_own_middlewares_are_read_from_its_render():
    """karakeep's builder passes `csp-karakeep` to both routes, and vault-mcp's to one."""
    assert rf.extra_middlewares(K8S_ROLES / "karakeep") == {"csp-karakeep": True}
    assert rf.extra_middlewares(K8S_ROLES / "vault-mcp") == {
        "vault-mcp-anthropic-only": False
    }
    assert rf.extra_middlewares(K8S_ROLES / "karma") == {}


def test_a_lan_only_entry_has_no_open_path():
    entry = k8s_entries()["navidrome"]
    assert rf.open_paths(entry) == ("/rest/",)
    assert rf.open_paths({**entry, "public_route": False}) == ()


def test_the_entrys_opt_out_makes_a_public_route_lan_only():
    entry = {**k8s_entries()["karma"], "public_route": False}
    assert rf.reachability(K8S_ROLES / "karma", entry) == rf.LAN


def test_an_api_only_entry_has_no_page_despite_its_host_rule():
    entry = {**k8s_entries()["karma"], "api_only": "machine keys only"}
    assert not rf.has_page(K8S_ROLES / "karma", entry)


def test_a_file_provider_route_is_read_from_traefiks_gate():
    """livesync's own role writes no IngressRoute, and its public name is in traefik's Secret."""
    entry = k8s_entries()["livesync"]
    live = K8S_ROLES / "livesync"
    assert rf.has_route(live, entry)
    assert rf.reachability(live, entry) == rf.PUBLIC
    assert not rf.has_page(live, entry)


def test_a_file_provider_route_on_a_local_name_is_lan_only():
    """homelab-mcp's entry carries no hostname, so its label comes from the router."""
    entry = k8s_entries()["homelab-mcp"]
    live = K8S_ROLES / "homelab-mcp"
    assert rf.route_label(live, entry) == "mcp"
    assert rf.reachability(live, entry) == rf.LAN


def test_a_service_nothing_routes_has_no_route(tmp_path):
    entry = k8s_entries()["livesync"]
    alone = shutil.copytree(K8S_ROLES / "livesync", tmp_path / "livesync")
    assert not rf.has_route(alone, entry)

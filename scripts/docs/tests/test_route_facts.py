"""Tests for scripts/docs/catalog_lib/route_facts.py.

Run: uv run pytest scripts/docs/tests/test_route_facts.py
"""

import shutil

from docs.catalog_lib import route_facts as rf
from lib.k8s_roles import k8s_entries
from lib.repo_paths import K8S_ROLES
from renderer.builders.edge import same_origin_clause


_DOORS_ONLY = """\
from renderer.builders import edge


def manifests(ctx):
    return {
        "ingressroute.yaml": [edge.monitoring_route(ctx, "/api/", ["10.42.0.0/16"])],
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


def test_a_host_rule_with_the_same_origin_clause_still_serves_a_page():
    """A page load carries no Origin, so longhorn's route serves one and its API door none."""
    assert rf.has_page(K8S_ROLES / "longhorn-ui", k8s_entries()["longhorn-ui"])
    assert rf._page_host(f"Host(`a.example`) && {same_origin_clause('a.example')}")
    assert not rf._page_host("Host(`a.example`) && Path(`/v1/nodes`)")


def test_a_builder_roles_own_middlewares_are_read_from_its_render():
    """karakeep's builder passes `csp-karakeep` to both routes, and vault-mcp's to one."""
    assert rf.extra_middlewares(K8S_ROLES / "karakeep") == {"csp-karakeep": True}
    assert rf.extra_middlewares(K8S_ROLES / "vault-mcp") == {
        "vault-mcp-anthropic-only": False
    }
    assert rf.extra_middlewares(K8S_ROLES / "karma") == {}


def test_the_open_path_note_says_which_names_skip_the_login():
    entry = k8s_entries()["navidrome"]
    public_only = {**entry, "bridge_bypass_local": False}
    assert rf.open_paths_note(entry) == "not on /rest/"
    assert rf.open_paths_note({**entry, "public_route": False}) == "not on /rest/"
    assert rf.open_paths_note(public_only) == "not on public /rest/"
    assert rf.open_paths_note({**public_only, "public_route": False}) == ""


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


def test_a_route_without_a_page_names_its_host_without_a_link():
    cell = rf.route_cell("loki", rf.LAN, page=False)
    assert cell == "`loki.local.<domain>` (no browser page, LAN only)"
    assert rf.linkify_fqdns(cell) == cell


def test_a_service_nothing_routes_has_no_route(tmp_path):
    entry = k8s_entries()["livesync"]
    alone = shutil.copytree(K8S_ROLES / "livesync", tmp_path / "livesync")
    assert not rf.has_route(alone, entry)

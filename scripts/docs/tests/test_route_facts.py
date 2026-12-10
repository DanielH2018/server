"""Tests for scripts/docs/catalog_lib/route_facts.py.

Run: uv run pytest scripts/docs/tests/test_route_facts.py
"""

import shutil

from docs.catalog_lib import route_facts as rf
from lib.estate import Inventory
from lib.k8s_roles import k8s_entries
from lib.repo_paths import K8S_ROLES


def _role(tmp_path, name, body=None):
    templates = tmp_path / name / "templates"
    templates.mkdir(parents=True)
    (tmp_path / name / "defaults").mkdir()
    (tmp_path / name / "defaults" / "main.yml").write_text("---\n")
    if body is not None:
        (templates / "ingressroute.yaml.j2").write_text(body)
    return tmp_path / name


def _isolated(tmp_path, estate_vars):
    return Inventory(
        estate_vars=estate_vars,
        k8s_vars=tmp_path / "k8s-vars.yml",
        host_vars=tmp_path / "hosts",
    )


def _group_vars(tmp_path, text):
    path = tmp_path / "estate-vars.yml"
    path.write_text(text)
    return _isolated(tmp_path, path)


def test_a_role_with_no_templates_directory_declares_no_route(tmp_path):
    role = tmp_path / "bare"
    (role / "defaults").mkdir(parents=True)
    (role / "defaults" / "main.yml").write_text("---\n")
    assert rf.ingressroute_templates(role) == []


def test_a_role_with_no_ingressroute_template_declares_no_route(tmp_path):
    role = _role(tmp_path, "media-volume")
    assert rf.ingressroute_templates(role) == []


def test_every_ingressroute_template_is_read_not_just_the_default_name(tmp_path):
    """A role can carry a second route in a template of another name."""
    role = _role(tmp_path, "loki", "{{ ingressroute(a) }}\n")
    (role / "templates" / "ingressroute-push.yaml.j2").write_text("x\n")
    assert len(rf.ingressroute_templates(role)) == 2


def test_public_route_enabled_reads_the_flag(tmp_path):
    assert rf.public_route_enabled(_group_vars(tmp_path, "k8s_public_route: true\n"))
    assert not rf.public_route_enabled(
        _group_vars(tmp_path, "k8s_public_route: false\n")
    )


def test_a_missing_group_vars_file_reads_as_off(tmp_path):
    """Under-reporting reachability is the safe error; over-reporting sends a reader
    to a name that does not resolve."""
    assert not rf.public_route_enabled(_isolated(tmp_path, tmp_path / "absent.yml"))


def test_unparseable_group_vars_reads_as_off(tmp_path):
    assert not rf.public_route_enabled(_group_vars(tmp_path, "k8s_public_route: [\n"))


def test_reachability_is_public_when_the_flag_is_on_and_the_role_opts_in(tmp_path):
    role = _role(tmp_path, "sonarr", "{{ ingressroute(a, b, c, d) }}\n")
    gv = _group_vars(tmp_path, "k8s_public_route: true\n")
    assert rf.reachability(role, gv) == rf.PUBLIC


def test_the_roles_own_opt_out_beats_the_cluster_flag(tmp_path):
    role = _role(tmp_path, "crowdsec", "{{ ingressroute(a, public=false) }}\n")
    gv = _group_vars(tmp_path, "k8s_public_route: true\n")
    assert rf.reachability(role, gv) == rf.LAN


def test_the_entrys_opt_out_beats_the_cluster_flag(tmp_path):
    """The shared default route passes the entry's `public_route` as an expression, so no
    `public=false` appears in any template the role renders from."""
    role = _role(tmp_path, "bazarr", "{{ ingressroute(a, b, c, d) }}\n")
    gv = _group_vars(tmp_path, "k8s_public_route: true\n")
    entry = {"name": "bazarr", "hostname": "bazarr", "public_route": False}
    assert rf.reachability(role, gv, entry) == rf.LAN


def test_whitespace_around_the_opt_out_is_tolerated(tmp_path):
    """The macro call is hand-written in each role, so spacing varies."""
    role = _role(tmp_path, "crowdsec", "{{ ingressroute(a, public = false) }}\n")
    gv = _group_vars(tmp_path, "k8s_public_route: true\n")
    assert rf.reachability(role, gv) == rf.LAN


def test_a_monitoring_route_only_role_is_lan_whatever_the_flag_says(tmp_path):
    """`monitoring_route()` ignores k8s_public_route, and a comment naming the other macro
    is not a call (ical-proxy's template says "not ingressroute()" in a `{# #}` block)."""
    role = _role(
        tmp_path,
        "ical-proxy",
        "{# monitoring_route, not ingressroute(): LAN-only #}\n"
        "{{ monitoring_route(a, b, c, '/calendar') }}\n",
    )
    gv = _group_vars(tmp_path, "k8s_public_route: true\n")
    assert rf.reachability(role, gv) == rf.LAN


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


def test_an_api_only_entry_has_no_page_despite_its_host_rule(tmp_path):
    role = _role(tmp_path, "crowdsec", "{{ ingressroute(a, public=false) }}\n")
    entry = {"name": "crowdsec", "api_only": "machine keys only"}
    assert not rf.has_page(role, entry)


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


def test_a_comment_quoting_the_opt_out_is_not_the_opt_out(tmp_path):
    """`k8s/roles/docs/` passed no `public` argument while explaining the one it dropped,
    so its route read as LAN-only for five weeks (#3148)."""
    role = _role(
        tmp_path,
        "docs",
        "{#\n  Public as well as LAN. This used to pass public=false, which was true\n"
        "  until 2026-08-24.\n#}\n{{ ingressroute(a, b, c, d) }}\n",
    )
    gv = _group_vars(tmp_path, "k8s_public_route: true\n")
    assert rf.reachability(role, gv) == rf.PUBLIC


def test_an_opt_out_explained_in_the_comment_above_it_still_counts(tmp_path):
    """crowdsec, deploy-ui and longhorn-ui all write the argument AND explain it, so
    blanking comments must not blank the call."""
    role = _role(
        tmp_path,
        "longhorn-ui",
        "{# `public=false`: the storage control plane never gets a public Host rule. #}\n"
        "{{ ingressroute(a, b, c, d, public=false) }}\n",
    )
    gv = _group_vars(tmp_path, "k8s_public_route: true\n")
    assert rf.reachability(role, gv) == rf.LAN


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
    expected = rf.PUBLIC if rf.public_route_enabled() else rf.LAN
    assert rf.reachability(live, entry=entry) == expected

    doors = shutil.copytree(live, tmp_path / "karma")
    (doors / "builder.py").write_text(_DOORS_ONLY)
    assert not rf.has_page(doors, entry)
    assert rf.reachability(doors, entry=entry) == rf.LAN


def test_a_builder_roles_own_middlewares_are_read_from_its_render():
    """karakeep's builder passes `csp-karakeep` to the default routes, and karma's nothing.

    Both resolve the shared default template, which passes no Middleware, so read as text
    karakeep would list none.
    """
    assert rf.extra_middlewares(K8S_ROLES / "karakeep") == ("csp-karakeep",)
    assert rf.extra_middlewares(K8S_ROLES / "karma") == ()

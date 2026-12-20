"""Tests for the rendered page: the HTML map, the topology diagram and the standalone SVG.

The model these render is built by `model_for` from the shared records, so every case
here is about what reaches the page: that it is self-contained, that inventory values
are escaped, that an uncollected cluster is drawn as unknown rather than as down, and
that a disarmed backup target is named.

Run: uv run pytest scripts/infra_map/tests/test_infra_map_render.py
"""

import inspect
import re
from pathlib import Path

from infra_map import gen_infra_map as g
from infra_map import diagram, groups, html_views, render, style

from _infra_map import (
    GLOBALS,
    ROLES,
    container,
    plain_host,
    live_ok,
    model_for,
    pi_host,
)


def rendered():
    return g.render_html(
        model_for(
            {
                "daniel-box": live_ok(
                    {("homelab", "traefik"): {"ready": 1, "desired": 1, "image": "t:1"}}
                ),
                "daniel-pi": live_ok({"sonarr": container()}),
            }
        )
    )


def test_render_html_is_self_contained():
    """It is opened over file://, so any external asset is a broken page."""
    page = rendered()
    for marker in ("http://", "https://", "<script", "src="):
        assert marker not in page, f"page must not reference {marker}"


def test_render_html_includes_both_hosts_and_their_services():
    page = rendered()
    for expected in ("daniel-box", "daniel-server", "sonarr", "traefik"):
        assert expected in page


def test_render_html_embeds_the_captioned_figure_not_the_bare_svg():
    """The page wants diagram_view; the standalone SVG wants diagram_svg_fragment.

    Both return an <svg> element and differ only in the <figure> wrapper and the
    caption, so swapping one for the other in render_html leaves every other assertion
    here passing and silently drops the caption off the page.
    """
    page = rendered()
    assert '<figure class="diagram">' in page
    assert "<figcaption>" in page


def test_render_html_escapes_values_from_the_inventory():
    host_vars = {
        "daniel-box": plain_host(),
        "daniel-server": plain_host(),
        "daniel-pi": pi_host([{"name": "<script>evil</script>", "port": 1}]),
    }
    page = g.render_html(g.build_model(GLOBALS, host_vars, {}, "now", ROLES))
    assert "<script>evil" not in page
    assert "&lt;script&gt;evil" in page


def test_render_html_names_an_unreachable_host_in_the_page():
    model = model_for(
        {
            "daniel-box": {"ok": False, "data": {}, "error": "ssh timed out"},
            "daniel-pi": live_ok({"sonarr": container()}),
        }
    )
    assert "ssh timed out" in g.render_html(model)


def test_the_pi_panel_says_when_its_containers_were_read():
    """The Pi is read at most weekly, so its panel names the read time, not the page's."""
    pi = {**live_ok({"sonarr": container()}), "collected_at": "2026-12-14 09:15 UTC"}
    page = g.render_html(model_for({"daniel-pi": pi}))
    assert "containers read 2026-12-14 09:15 UTC" in page


def test_the_diagram_is_well_formed_svg():
    """Hand-authored markup — one stray tag would break the whole page."""
    from xml.etree import ElementTree

    ElementTree.fromstring(diagram.diagram_svg_fragment(model_for({})))


def test_the_diagram_labels_edges_with_addresses_from_the_inventory():
    """The reason it is generated: renaming a VIP must move the label."""
    global_vars = {
        **GLOBALS,
        "k3s_metallb_ingress_vip": "10.9.9.9",
        "domain": "example.test",
    }
    model = g.build_model(
        global_vars,
        {"daniel-box": plain_host(), "daniel-pi": pi_host([])},
        {},
        "now",
        ROLES,
    )
    figure = diagram.diagram_view(model)
    assert "10.9.9.9" in figure
    assert "example.test" in figure


def test_the_diagram_reports_a_disarmed_backup_target():
    """A target with no URL rendering as healthy is the miss worth guarding."""
    cluster = {
        "ok": True,
        "error": "",
        "nodes": {},
        "pods": [],
        "volumes": 0,
        "backup_targets": [
            {"name": "r2", "url": "", "armed": False, "available": False}
        ],
    }
    assert "disarmed" in diagram.diagram_view(model_for({}, cluster))


def test_an_uncollected_cluster_does_not_claim_the_backups_are_disarmed():
    """Disarmed is a deliberate state here — a failed query must not announce it."""
    figure = diagram.diagram_view(model_for({}))
    assert "disarmed" not in figure
    assert "not collected" in figure


def test_an_uncollected_cluster_does_not_paint_its_nodes_down():
    """Same false alarm on the nodes: unknown is not NotReady."""
    figure = diagram.diagram_view(model_for({}))
    assert "s-down" not in figure
    assert "s-unknown" in figure


def test_the_storage_plane_is_not_reddened_by_a_route_only_service():
    """longhorn-ui declares an IngressRoute; its Deployment is the chart's, in
    another namespace, so the name lookup reports it missing. The storage plane
    must not inherit that — it is read from the volumes."""
    cluster = {
        "ok": True,
        "error": "",
        "nodes": {},
        "pods": [],
        "volumes": 42,
        "backup_targets": [],
    }
    figure = diagram.diagram_view(model_for({}, cluster))
    longhorn = figure[figure.index('y="706"') - 60 : figure.index('y="706"')]
    assert "s-missing" not in longhorn


def test_a_services_node_placement_reaches_the_page():
    """Placement is collected for a reason; an untagged service hides it."""
    service = {
        "name": "sonarr",
        "status": "healthy",
        "hostname": None,
        "port": None,
        "authelia": False,
        "networks": [],
        "namespace": "homelab",
        "declared": True,
        "detail": "",
        "nodes": ["daniel-server"],
    }
    assert "daniel-server" in html_views._service_row(service)


def _svg():
    return g.render_svg(
        model_for(
            {
                "daniel-box": live_ok(
                    {("homelab", "traefik"): {"ready": 1, "desired": 1, "image": "t:1"}}
                ),
                "daniel-pi": live_ok({"sonarr": container()}),
            }
        )
    )


def test_svg_is_a_standalone_document():
    out = _svg()
    assert out.lstrip().startswith("<svg")
    assert out.rstrip().endswith("</svg>")
    assert "<figure" not in out
    assert "<html" not in out.lower()


def test_svg_carries_its_own_styles():
    """The whole point of the task.

    diagram_svg_fragment's colours come from the page-level STYLE block. Embedded in
    Markdown there is no page, so an SVG without an inline <style> renders as
    unstyled black boxes -- which looks like a broken diagram, not a missing
    stylesheet.
    """
    out = _svg()
    assert "<style" in out
    style_block = out.split("<style")[1].split("</style>")[0]
    assert ".box" in style_block
    assert ".edge" in style_block


def test_svg_declares_the_xml_namespace():
    """A bare <svg> works inside HTML; a .svg served on its own is parsed as XML."""
    assert 'xmlns="http://www.w3.org/2000/svg"' in _svg()


def test_svg_declares_a_viewbox():
    """Without a viewBox an embedded SVG does not scale to its container."""
    assert 'viewBox="' in _svg()


def test_svg_keeps_the_status_tinting():
    """Live status is the reason this diagram beats a static one."""
    assert "s-" in _svg(), "no status classes on any node"


def test_svg_parses_as_xml():
    """An SVG that does not parse renders as nothing, with no error anywhere."""
    import xml.etree.ElementTree as ET

    ET.fromstring(_svg())


def test_svg_ends_with_exactly_one_newline():
    """A file the end-of-file-fixer prek hook rewrites breaks the docs-refresh cron.

    That cron commits generated files with hooks running, so a hook that modifies
    one aborts the commit on every run until the generator is fixed. Canonical
    output at the source is what stops that.
    """
    out = _svg()
    assert out.endswith("\n")
    assert not out.endswith("\n\n")


def test_the_facade_re_exports_the_grouping_gen_infra_map_imports():
    """gen_infra_map imports group_services from render; it is defined in groups.

    The facade is the only import site the entry point knows about, so a split that
    dropped the re-export would break the CLI while every module still imported.
    """
    assert render.group_services is groups.group_services


def test_every_status_label_has_a_dot_colour_in_the_stylesheet():
    """A label with no .dot.<key> rule renders an invisible dot in the legend.

    STATUS_LABELS and STYLE are edited independently — the labels are the vocabulary
    model.py assigns, the rules are CSS — so nothing but this pairs them up.
    """
    assert len(style.STATUS_LABELS) >= 8, "the status vocabulary went empty"
    missing = [k for k in style.STATUS_LABELS if f".dot.{k}" not in style.STYLE]
    assert missing == []


def test_a_status_with_no_dot_rule_is_caught():
    """The RED half of the pair above: the check fails on a label CSS does not colour."""
    labels = {**style.STATUS_LABELS, "invented": "Invented"}
    missing = [k for k in labels if f".dot.{k}" not in style.STYLE]
    assert missing == ["invented"]


_REPO = Path(diagram.__file__).resolve().parents[2]

_SHAPE_CITATION = re.compile(
    r"The diagram's <em>shape</em> is fixed in <code>(scripts/[^<]+)</code>"
)


def _cited_script_paths(page: str) -> list[str]:
    """Every `<code>scripts/….py</code>` path the page points a reader at."""
    return re.findall(r"<code>[^<]*?(scripts/[^\s<]+\.py)", page)


def test_every_script_path_the_page_cites_exists_on_disk():
    """The footer is a reader's route into the code, so a moved module strands them.

    Nothing else guards it. `tests/repo/docs/test_documented_paths_exist.py` only
    checks citations carrying a `:line`, and these carry none.
    """
    cited = _cited_script_paths(rendered())
    assert len(cited) >= 2, "the footer stopped citing any script path"
    assert [p for p in cited if not (_REPO / p).is_file()] == []


def test_a_cited_path_that_no_longer_exists_is_caught():
    """The RED half of the pair above."""
    stale = "<code>scripts/infra_map/render_html_views.py</code>"
    cited = _cited_script_paths(stale)
    assert [p for p in cited if not (_REPO / p).is_file()] == cited


def _shape_citation(page: str) -> str:
    """The path the page's shape sentence sends a reader to, `''` if it says nothing."""
    match = _SHAPE_CITATION.search(page)
    return match.group(1) if match else ""


def _module_that_draws_the_diagram() -> str:
    source = inspect.getsourcefile(diagram.diagram_svg_fragment)
    assert source is not None, "diagram_svg_fragment has no source file"
    return f"scripts/infra_map/{Path(source).name}"


def test_the_footer_names_the_module_that_actually_draws_the_diagram():
    """`gen_infra_map.py` is the CLI and has never held a coordinate.

    The shape sentence sends a reader who wants to move a box, so it has to name the
    module defining `diagram_svg_fragment` — wherever that module is split to next.
    """
    assert _shape_citation(rendered()) == _module_that_draws_the_diagram()


def test_a_footer_naming_the_cli_for_the_shape_is_caught():
    """The RED half: a footer text that names the CLI."""
    stale = (
        "The diagram's <em>shape</em> is fixed in "
        "<code>scripts/infra_map/gen_infra_map.py</code> — those edges"
    )
    assert _shape_citation(stale) != _module_that_draws_the_diagram()

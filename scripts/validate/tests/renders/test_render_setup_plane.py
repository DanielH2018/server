"""Tests for validate.render_lib.setup_plane — the host component render guard.

The census this guard runs over is a glob, so `MUST_FIND` names templates the discovery must
return. Without it a rename that emptied the glob would leave the guard passing over nothing.
"""

import pytest

from validate.render_lib import setup_plane as v

# One per shape the guard covers: a rename or move fails HERE with the member named instead of
# shrinking the set.
MUST_FIND = frozenset(
    {
        "hosts/components/k3s-server/templates/netplan-static-address.yaml.j2",
        "hosts/components/k3s-host-dns/templates/host-corefile.j2",
        "hosts/components/claude-code/templates/claude-triage-config.env.j2",
        "hosts/components/claude-code/templates/claude-clone-sync.service.j2",
        "hosts/components/pi-resolver/templates/resolv.conf.j2",
        "hosts/components/nut-secondary/templates/host-upsmon.conf.j2",
        "hosts/components/hypervisor/templates/staging-nwfilter.xml.j2",
        "hosts/components/claude-code/templates/claude-rootq.sudoers.j2",
        "hosts/components/integrity-scans/templates/rkhunter.conf.local.j2",
    }
)


@pytest.fixture(scope="module")
def known():
    return v.secret_names() | v.inventory_names()


def test_the_census_finds_the_named_component_templates():
    """Non-vacuity: the glob must return these by name, not merely return something."""
    found = {v.repo_relative(p) for p in v.discover_templates()}
    assert MUST_FIND <= found, f"discovery lost: {sorted(MUST_FIND - found)}"
    assert len(found) >= 106


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        # `indent` concatenates onto the undefined, which must record the name like a print.
        pytest.param(
            "key: |\n  {{ an_indented_name_nothing_defines | indent(2) }}\n",
            "an_indented_name_nothing_defines",
            id="undefined-through-indent",
        ),
        pytest.param("a:\n\t- broken: : :\n", "invalid YAML", id="broken-yaml"),
        pytest.param("a: {% if %}\n", "render error", id="jinja-syntax-error"),
    ],
)
def test_a_template_that_does_not_render_to_yaml_is_flagged(
    tmp_path, known, text, problem
):
    ctx = v.render_context(
        v.COMPONENTS / "pi-resolver", overrides=v.HOST_RENDER_CONTEXT
    )
    tpl = tmp_path / "role" / "templates" / "creds.yaml.j2"
    tpl.parent.mkdir(parents=True)
    tpl.write_text(text)
    problems = v.check_template(tpl, ctx, known)
    assert problems and problem in problems[0]


def test_a_component_template_reading_a_name_nothing_defines_is_flagged(
    tmp_path, known
):
    component = tmp_path / "widget"
    (component / "templates").mkdir(parents=True)
    (component / "component.yml").write_text("defaults: {widget_unit: w.service}\n")
    tpl = component / "templates" / "widget.conf.j2"
    tpl.write_text("{{ widget_gone }}\n")
    problems = v.check_role_template(tpl, known, tmp_path)
    assert problems and "widget_gone" in problems[0]

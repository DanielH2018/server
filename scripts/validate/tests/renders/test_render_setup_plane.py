"""Tests for validate.render_lib.setup_plane — the host component render guard.

Every rule here is an accept/reject pair: a guard that fires on
everything and one that fires on nothing look identical from the passing side alone.

The census this guard runs over is a glob, so it also carries a non-vacuity assertion —
`MUST_FIND`, a frozenset of templates the discovery must return by name. Without it a rename
that emptied the glob would leave every test below passing over nothing.
"""

import pytest

from validate.render_lib import setup_plane as v

# One per shape the guard covers: a rename or move fails HERE with the member named instead of
# shrinking the set.
MUST_FIND = frozenset(
    {
        "hosts/components/k3s-host-dns/templates/netplan-dns.yaml.j2",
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


@pytest.fixture(scope="module")
def ctx():
    return v.render_context(
        v.COMPONENTS / "pi-resolver", overrides=v.HOST_RENDER_CONTEXT
    )


def _rel(path):
    return v.repo_relative(path)


def test_the_census_finds_the_named_component_templates():
    """Non-vacuity: the glob must return these by name, not merely return something."""
    found = {_rel(p) for p in v.discover_templates()}
    assert MUST_FIND <= found, f"discovery lost: {sorted(MUST_FIND - found)}"
    assert len(found) >= 106


def test_an_undefined_variable_reached_through_indent_is_flagged(tmp_path, ctx, known):
    """`indent` concatenates onto the undefined, which must record the name like a print."""
    tpl = tmp_path / "role" / "templates" / "creds.yaml.j2"
    tpl.parent.mkdir(parents=True)
    tpl.write_text("key: |\n  {{ an_indented_name_nothing_defines | indent(2) }}\n")
    problems = v.check_template(tpl, ctx, known)
    assert any("an_indented_name_nothing_defines" in p for p in problems)


def test_broken_yaml_is_flagged(tmp_path, ctx, known):
    tpl = tmp_path / "role" / "templates" / "broken.yaml.j2"
    tpl.parent.mkdir(parents=True)
    tpl.write_text("a:\n\t- broken: : :\n")
    problems = v.check_template(tpl, ctx, known)
    assert problems
    assert "invalid YAML" in problems[0]


def test_a_non_yaml_template_is_not_parsed_as_yaml(tmp_path, ctx, known):
    """A Corefile or a libvirt XML is rendered, never YAML-parsed — it would never parse."""
    tpl = tmp_path / "role" / "templates" / "host-corefile.j2"
    tpl.parent.mkdir(parents=True)
    tpl.write_text(".:53 {\n    forward . 1.1.1.1\n}\n")
    assert v.check_template(tpl, ctx, known) == []


def test_a_jinja_syntax_error_is_flagged(tmp_path, ctx, known):
    tpl = tmp_path / "role" / "templates" / "syntax.yaml.j2"
    tpl.parent.mkdir(parents=True)
    tpl.write_text("a: {% if %}\n")
    problems = v.check_template(tpl, ctx, known)
    assert problems
    assert "render error" in problems[0]


def test_the_secret_registry_is_read_by_name_only():
    """Names, never values — the registry is plaintext precisely because it holds no value."""
    names = v.secret_names()
    assert "longhorn_b2_key_id" in names
    assert len(names) >= 50


def test_a_borrowing_component_supplies_its_defaults_and_secret_values(tmp_path):
    """Both halves: the borrowed component gets the names, another component does not."""
    component = tmp_path / "widget"
    component.mkdir()
    (component / "component.yml").write_text(
        "component: widget-owner\n"
        "defaults: {widget_agents_present: [a]}\n"
        "outputs:\n"
        "  - {src: templates/x.j2, keys: [widget_token]}\n"
    )
    supplied = v.component_supplied("widget-owner", tmp_path)
    assert supplied == {"widget_agents_present", "widget_token_value"}
    assert v.component_supplied("other", tmp_path) == frozenset()


def _component_template(root, text: str, defaults: str):
    component = root / "widget"
    (component / "templates").mkdir(parents=True)
    (component / "defaults").mkdir()
    (component / "component.yml").write_text("defaults: {widget_unit: w.service}\n")
    (component / "defaults" / "main.yml").write_text(defaults)
    (component / "templates" / "pins.j2").write_text("{% set port = 1 %}\n")
    tpl = component / "templates" / "widget.conf.j2"
    tpl.write_text(text)
    return tpl


def test_a_components_template_is_discovered_and_its_shell_template_is_not(tmp_path):
    tpl = _component_template(tmp_path, "x\n", "widget_on: true\n")
    shell = tpl.parent / "run.sh.j2"
    shell.write_text("echo\n")
    found = v.discover_templates(tmp_path)
    assert tpl in found
    assert shell not in found


def test_a_component_template_reading_a_name_nothing_defines_is_flagged(
    tmp_path, known
):
    tpl = _component_template(tmp_path, "{{ widget_gone }}\n", "widget_on: true\n")
    problems = v.check_role_template(tpl, known, tmp_path)
    assert problems and "widget_gone" in problems[0]

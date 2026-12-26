"""The context `renderer_lib.context` builds: the toposorted `services` and the `hosts` layer.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_context.py
"""

import jinja2
import pytest
import yaml

from lib.guard_jinja_env import template_env
from lib.estate import Estate, Inventory
from lib.inventory_lists import host_vars_file
from lib.render_guard import StrictChainableUndefined, load_yaml
from lib.repo_paths import K8S_ROLES, K8S_SERVICES
from renderer import shadow_diff
from renderer.renderer_lib.context import sorted_services, template_context

ROLE = K8S_ROLES / "littlelink"


@pytest.fixture(scope="module")
def ctx():
    return template_context(ROLE, shadow_diff.stub_vars())


def _names(entries):
    return [e["name"] for e in entries]


def test_the_pi_client_ip_is_the_pis_own_server_ip(ctx):
    pi_ip = Estate().own_vars("daniel-pi")["server_ip"]
    assert _render(ctx, "{{ k8s_pi_client_ip }}") == pi_ip
    # A bare `server_ip` would be some host's address, just the wrong one.
    assert "server_ip" not in ctx


def _render(ctx, text):
    env = template_env(ROLE / "templates", undefined_cls=StrictChainableUndefined)
    return env.from_string(text).render(ctx)


def test_an_undefined_attribute_with_a_default_is_clean(ctx):
    text = "{{ hosts['daniel-pi'].no_such_key | default('fallback') }}"
    assert _render(ctx, text) == "fallback"


def _inventory(tmp_path, **edits):
    """Each host's layer and the shared layer (`group`) as the renderer reads them, `edits` applied."""
    real = Estate()
    host_vars = tmp_path / "hosts"
    for host in real.hosts():
        layer = real.own_vars(host)
        edit = edits.get(host.replace("-", "_"))
        host_file = host_vars_file(host, host_vars)
        host_file.parent.mkdir(parents=True)
        host_file.write_text(yaml.safe_dump(edit(layer) if edit else layer))
    services = tmp_path / "services.yml"
    entries = load_yaml(K8S_SERVICES)["containers_list"]
    edit = edits.get("services")
    services.write_text(
        yaml.safe_dump({"containers_list": edit(entries) if edit else entries})
    )
    estate_vars = tmp_path / "estate-vars.yml"
    group, edit = real.group_vars, edits.get("group")
    estate_vars.write_text(yaml.safe_dump(edit(group) if edit else group))
    return Inventory(
        estate_vars=estate_vars,
        k8s_vars=tmp_path / "k8s-vars.yml",
        host_vars=host_vars,
        services=services,
    )


def test_template_context_installs_the_sorted_view_over_a_reordered_list(tmp_path):
    def reverse(entries):
        return entries[::-1]

    inventory = _inventory(tmp_path, services=reverse)
    reordered = reverse(load_yaml(K8S_SERVICES)["containers_list"])
    ctx = template_context(ROLE, shadow_diff.stub_vars(), inventory=inventory)

    expected = _names(sorted_services(reordered))
    assert expected != _names(reordered)
    assert _names(ctx["services"]) == expected


def test_a_value_naming_an_undefined_variable_is_flagged(tmp_path):
    def add(layer):
        return {**layer, "zz": "a-{{ no_such_name }}", "yy": "{{ no_such_name }}"}

    inventory = _inventory(tmp_path, group=add)
    ctx = template_context(ROLE, shadow_diff.stub_vars(), inventory=inventory)
    for name in ("zz", "yy"):
        # Left undefined rather than resolved to STUB or None, so reading it stops a render.
        with pytest.raises(jinja2.UndefinedError, match=name):
            _render(ctx, f"{{{{ {name} }}}}")

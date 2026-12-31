"""The context `renderer_lib.context` builds: the toposorted `services` and the `hosts` layer.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_context.py
"""

import jinja2
import pytest
import yaml

from lib.guard_jinja_env import template_env
from lib.estate import Estate, Inventory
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
    pi_ip = Estate().own_vars("daniel-pi0")["server_ip"]
    assert _render(ctx, "{{ k8s_pi_client_ip }}") == pi_ip
    # A bare `server_ip` would be some host's address, just the wrong one.
    assert "server_ip" not in ctx


def _render(ctx, text):
    env = template_env(ROLE / "templates", undefined_cls=StrictChainableUndefined)
    return env.from_string(text).render(ctx)


def test_template_context_installs_the_sorted_view_over_a_reordered_list(tmp_path):
    reordered = load_yaml(K8S_SERVICES)["containers_list"][::-1]
    services = tmp_path / "services.yml"
    services.write_text(yaml.safe_dump({"containers_list": reordered}))
    inventory = Inventory(services=services)
    ctx = template_context(ROLE, shadow_diff.stub_vars(), inventory=inventory)

    expected = _names(sorted_services(reordered))
    assert expected != _names(reordered)
    assert _names(ctx["services"]) == expected


def test_a_value_naming_an_undefined_variable_is_flagged(tmp_path):
    added = {"zz": "a-{{ no_such_name }}", "yy": "{{ no_such_name }}"}
    estate = tmp_path / "estate-vars.yml"
    estate.write_text(yaml.safe_dump(Estate().group_vars | added))
    k8s_vars = tmp_path / "none.yml"
    inventory = Inventory(estate_vars=estate, k8s_vars=k8s_vars)
    ctx = template_context(ROLE, shadow_diff.stub_vars(), inventory=inventory)
    for name in ("zz", "yy"):
        # Left undefined rather than resolved to STUB or None, so reading it stops a render.
        with pytest.raises(jinja2.UndefinedError, match=name):
            _render(ctx, f"{{{{ {name} }}}}")

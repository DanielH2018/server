"""The context `renderer_lib.context` builds: `services` in file order and the `hosts` layer.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_context.py
"""

import jinja2
import pytest
import yaml

from lib.estate import Estate, Inventory
from lib.repo_paths import K8S_ROLES
from renderer.template_filters.secret_stubs import stub_vars
from renderer.renderer_lib.context import render_context
from renderer.renderer_lib.environment import strict_env

ROLE = K8S_ROLES / "littlelink"


@pytest.fixture(scope="module")
def ctx():
    return render_context(ROLE, overrides=stub_vars())


def test_the_pi_client_ip_is_the_pis_own_server_ip(ctx):
    pi_ip = Estate().own_vars("daniel-pi0")["server_ip"]
    assert _render(ctx, "{{ k8s_pi_client_ip }}") == pi_ip
    # A bare `server_ip` would be some host's address, just the wrong one.
    assert "server_ip" not in ctx


def _render(ctx, text):
    env = strict_env(ROLE / "templates")
    return env.from_string(text).render(ctx)


def test_a_value_naming_an_undefined_variable_is_flagged(tmp_path):
    added = {"zz": "a-{{ no_such_name }}", "yy": "{{ no_such_name }}"}
    estate = tmp_path / "estate-vars.yml"
    estate.write_text(yaml.safe_dump(Estate().group_vars | added))
    k8s_vars = tmp_path / "none.yml"
    inventory = Inventory(estate_vars=estate, k8s_vars=k8s_vars)
    ctx = render_context(ROLE, overrides=stub_vars(), inventory=inventory)
    for name in ("zz", "yy"):
        # Left undefined, so reading it stops a render.
        with pytest.raises(jinja2.UndefinedError, match=name):
            _render(ctx, f"{{{{ {name} }}}}")

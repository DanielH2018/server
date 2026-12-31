"""Only the UPS shutdown chain renders upsd's FSD-capable login.

`nut_monitor_password` is the `upsmon` primary login. It can raise FSD, which powers off every
armed node. The in-cluster nut role's own upsmon and the hosts' secondaries (`nut-secondary`) need
it. Anything that only reads the UPS takes the read-only `nut_ha_password` login instead.

The census reads the render of every role and host component with the password set to its stub, and
counts the renders that carry the stub, so a template aliasing the secret through a second variable
is caught where a scan of template source would miss it. Beside each plane's manifest
and config templates it reads every `*.sh.j2` and every k8s `Dockerfile*.j2`, the two
classes `_k8s_render.rendered_texts` skips.

Run: uv run pytest tests/services/network/test_nut_fsd_login_confined.py
"""

import pytest
from _k8s_render import rendered_build_texts, rendered_texts
from _setup_render import render_setup_texts
from lib.repo_paths import K8S_ROLES
from renderer.shadow_diff import stub_vars
from validate.render_lib.setup_plane import COMPONENTS
from _shell_render import render_shell_texts

SHUTDOWN_CHAIN = frozenset({"k8s/nut", "components/nut-secondary"})
# The value the shared k8s render already carries, so only the host planes render again.
STUB = str(stub_vars()["nut_monitor_password"])


def _roles_naming_the_login() -> set[str]:
    """`<plane>/<role>` for every role or component whose template SOURCE names the login."""
    roles = {
        f"k8s/{path.relative_to(K8S_ROLES).parts[0]}"
        for path in K8S_ROLES.glob("*/templates/**/*.j2")
        if "nut_monitor_password" in path.read_text()
    }
    components = {
        f"components/{path.relative_to(COMPONENTS).parts[0]}"
        for path in COMPONENTS.glob("*/templates/**/*.j2")
        if "nut_monitor_password" in path.read_text()
    }
    return roles | components


def _roles_rendering_the_login() -> set[str]:
    """Every role whose render carries the primary login's VALUE, so an alias is counted."""
    overrides = {"nut_monitor_password": STUB}
    planes = (
        ("k8s", rendered_texts()),
        ("k8s", rendered_build_texts()),
        ("components", render_setup_texts(overrides)),
    )
    rows = [
        (f"{plane}/{role}", text) for plane, texts in planes for role, _, text in texts
    ]
    # Shell rows name their own plane: `*.sh.j2` lives on both.
    rows += [
        (f"{plane}/{role}", text)
        for plane, role, _, text in render_shell_texts(overrides)
    ]
    return {role for role, text in rows if STUB in text}


@pytest.fixture(scope="module")
def holders() -> set[str]:
    return _roles_rendering_the_login()


def test_an_alias_of_the_login_reaches_a_k8s_shell_render(tmp_path):
    role = tmp_path / "k8s" / "aliasing_role"
    (role / "templates").mkdir(parents=True)
    (role / "defaults").mkdir()
    (role / "defaults" / "main.yml").write_text(
        'upsmon_secret: "{{ nut_monitor_password }}"\n'
    )
    script = role / "templates" / "probe.sh.j2"
    script.write_text("#!/bin/bash\nupsc -p '{{ upsmon_secret }}'\n")
    texts = render_shell_texts({"nut_monitor_password": STUB}, [script])
    assert texts == (
        ("k8s", "aliasing_role", "probe.sh.j2", f"#!/bin/bash\nupsc -p '{STUB}'\n"),
    )


def test_only_the_shutdown_chain_renders_the_primary_login(holders):
    """Any other role here can raise FSD and only needs reads."""
    assert holders == SHUTDOWN_CHAIN


def test_the_render_census_covers_every_role_naming_the_login(holders):
    """A role in a plane or template class no render accessor reaches would drop out silently."""
    assert _roles_naming_the_login() <= holders

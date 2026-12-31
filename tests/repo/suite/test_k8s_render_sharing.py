"""`_k8s_render.tag_renderer`: which `render_tag` calls the shared render answers.

Run: uv run pytest tests/repo/suite/test_k8s_render_sharing.py
"""

import pytest

from _k8s_render import rendered_tags, tag_renderer
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.cluster import render_tag
from renderer.template_filters.secret_stubs import stub_vars

ROLE = "configarr"


def _recording(calls: list):
    def real(tag, stubs, *rest, **kwargs):
        calls.append(tag)
        return render_tag(tag, stubs, *rest, **kwargs)

    return tag_renderer(real)


@pytest.mark.parametrize("extra", [{}, {"roles": K8S_ROLES}])
def test_a_plain_stub_render_is_served_and_equals_a_direct_one(extra):
    calls = []
    served = _recording(calls)(ROLE, stub_vars(), **extra)
    assert calls == []
    assert served is rendered_tags()[ROLE]
    assert served == render_tag(ROLE, stub_vars())


def test_a_render_with_another_stub_role_tree_or_argument_is_not_served(tmp_path):
    calls = []
    render = _recording(calls)
    roles = tmp_path / "roles"
    roles.symlink_to(K8S_ROLES)
    render(ROLE, {**stub_vars(), "domain": "other.example"})
    render(ROLE, stub_vars(), roles=roles)
    render(ROLE, stub_vars(), {})
    assert calls == [ROLE] * 3

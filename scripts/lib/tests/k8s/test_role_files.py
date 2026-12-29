"""`role_files`: the path a template names from its role, resolved in the renderer's environment.

Run: uv run pytest scripts/lib/tests/k8s/test_role_files.py
"""

from pathlib import Path

import pytest

from renderer.renderer_lib.environment import renderer_env


@pytest.fixture
def tree(tmp_path):
    """A repo with two k8s roles, `reader` and `owner`, and a file outside every role."""
    roles = tmp_path / "k8s" / "roles"
    for role in ("reader", "owner"):
        (roles / role / "files").mkdir(parents=True)
        (roles / role / "templates").mkdir()
        (roles / role / "files" / "a.txt").write_text(f"{role}'s a.txt\n")
    (tmp_path / "hosts" / "lib").mkdir(parents=True)
    (tmp_path / "hosts" / "lib" / "host_lib.py").write_text("HOST = 1\n")
    return roles / "reader"


def _render(role, source: str, **ctx) -> str:
    env = renderer_env(role / "templates")
    return env.from_string(source).render(ctx)


def test_a_cross_role_file_is_named_in_the_sibling_role(tree):
    source = "{{ role_file('files/a.txt', role='owner') }}"
    named = Path(_render(tree, source, role_path=str(tree)))
    assert named.read_text() == "owner's a.txt\n"


def test_a_repo_file_is_named_from_the_repository_root(tree):
    source = "{{ repo_file('hosts/lib/host_lib.py') }}"
    named = Path(_render(tree, source, role_path=str(tree)))
    assert named.read_text() == "HOST = 1\n"

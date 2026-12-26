"""`targets.render_targets` lists what a role has to render, and holds its named members.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_targets.py
"""

from pathlib import Path

import pytest

from renderer.renderer_lib.targets import render_targets, renders


def _file(roles: Path, rel: str) -> None:
    path = roles / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n")


def test_a_role_with_nothing_to_render_is_left_out(tmp_path):
    services, roles = tmp_path / "services.yml", tmp_path / "roles"
    services.write_text("containers_list:\n  - name: empty\n")
    _file(roles, "empty/defaults/main.yml")
    assert render_targets(services, roles) == []


@pytest.mark.parametrize(
    ("entry", "rel"),
    [
        ({}, "builder.py"),
        ({"port": 80}, "defaults/main.yml"),
        ({"hostname": "demo"}, "defaults/main.yml"),
        ({}, "files/upstream/crds.yml"),
    ],
)
def test_a_builder_a_shared_default_or_a_vendored_file_renders(tmp_path, entry, rel):
    roles = tmp_path / "roles"
    _file(roles, f"demo/{rel}")
    assert renders({"name": "demo", **entry}, roles)


def test_the_set_holds_its_named_members():
    # traefik-crds is the member only a vendored manifest admits.
    assert {"pihole", "traefik", "flux", "traefik-crds"} <= set(render_targets())

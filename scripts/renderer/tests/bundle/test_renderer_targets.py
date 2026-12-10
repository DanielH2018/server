"""`targets.render_targets` lists what a role has to render, and holds its named members.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_targets.py
"""

from pathlib import Path

import pytest

from renderer.renderer_lib.targets import render_targets, renders

# traefik-crds is the member only a vendored manifest admits.
MEMBER_FLOOR = {"pihole", "traefik", "flux", "traefik-crds"}


def _tree(tmp_path: Path, entries: str) -> tuple[Path, Path]:
    services = tmp_path / "services.yml"
    services.write_text(f"containers_list:\n{entries}")
    return services, tmp_path / "roles"


def _file(roles: Path, rel: str) -> None:
    path = roles / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n")


def test_a_role_with_nothing_to_render_is_left_out(tmp_path):
    services, roles = _tree(tmp_path, "  - name: empty\n")
    _file(roles, "empty/defaults/main.yml")
    assert render_targets(services, roles) == []


@pytest.mark.parametrize(
    ("entry", "rel"),
    [
        ({}, "templates/deployment.yaml.j2"),
        ({}, "builder.py"),
        ({"port": 80}, "defaults/main.yml"),
        ({"hostname": "demo"}, "defaults/main.yml"),
        ({}, "files/upstream/crds.yml"),
    ],
)
def test_a_template_a_builder_a_shared_default_or_a_vendored_file_renders(
    tmp_path, entry, rel
):
    roles = tmp_path / "roles"
    _file(roles, f"demo/{rel}")
    assert renders({"name": "demo", **entry}, roles)


def test_a_config_template_alone_does_not_render(tmp_path):
    roles = tmp_path / "roles"
    _file(roles, "demo/templates/config/app.yaml.j2")
    assert not renders({"name": "demo"}, roles)


def test_the_set_holds_its_named_members():
    assert MEMBER_FLOOR - set(render_targets()) == set()


def test_a_set_without_traefik_fails_the_floor(tmp_path):
    entries = "".join(f"  - name: {name}\n" for name in sorted(MEMBER_FLOOR))
    services, roles = _tree(tmp_path, entries)
    for name in MEMBER_FLOOR - {"traefik"}:
        _file(roles, f"{name}/templates/deployment.yaml.j2")
    assert MEMBER_FLOOR - set(render_targets(services, roles)) == {"traefik"}


def test_a_missing_service_list_renders_nothing(tmp_path):
    assert render_targets(tmp_path / "absent.yml", tmp_path) == []

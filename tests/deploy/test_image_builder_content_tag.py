#!/usr/bin/env python3
"""Guards the image-builder's content tag: the immutable second name every build pushes.

The failure is not a build that breaks. It is a tag that stays still while the image changes,
which ships a stale image behind a fresh-looking name and reads green throughout. Each build
input must therefore move the tag.

Run: uv run pytest tests/deploy/test_image_builder_content_tag.py
"""

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from renderer.renderer_lib.derived import content_tag
from renderer.builders.image_context import context_data


# The `sha-` prefix tells a content tag from `latest` and `buildcache`; the 12-hex length keeps
# the tag a legal Docker reference.
TAG_RE = re.compile(r"^sha-[0-9a-f]{12}$")


def _build(role: Path) -> dict:
    """A role's image-builder variables: one Dockerfile, one context template, one plain file."""
    (role / "Dockerfile.j2").write_text("FROM alpine:3.24\nRUN true\n")
    (role / "extensions.sh.j2").write_text("echo hi\n")
    (role / "app.py").write_text("print(1)\n")
    return {
        "role_path": str(role),
        "image_builder_dockerfile": str(role / "Dockerfile.j2"),
        "image_builder_context": {str(role / "extensions.sh.j2"): "extensions.sh"},
        "image_builder_context_files": {str(role / "app.py"): "app.py"},
    }


@pytest.mark.parametrize(
    ("change", "moves"),
    [
        (lambda role, v: None, False),
        (lambda role, v: (role / "Dockerfile.j2").write_text("FROM alpine\n"), True),
        (lambda role, v: (role / "extensions.sh.j2").write_text("echo bye\n"), True),
        # homelab-mcp's app.py arrives this way, read as it is.
        (lambda role, v: (role / "app.py").write_text("print(2)\n"), True),
        # The destination is where the Dockerfile's COPY finds the file.
        (
            lambda role, v: v["image_builder_context"].update(
                {str(role / "extensions.sh.j2"): "setup.sh"}
            ),
            True,
        ),
        # n8n and nut pass a Dockerfile and nothing else.
        (
            lambda role, v: v.update(
                image_builder_context={}, image_builder_context_files={}
            ),
            True,
        ),
    ],
    ids=[
        "nothing",
        "dockerfile",
        "context-template",
        "context-file",
        "context-destination",
        "context-removed",
    ],
)
def test_the_tag_moves_exactly_when_a_build_input_does(
    tmp_path: Path, change: Callable[[Path, dict], object], moves: bool
) -> None:
    variables = _build(tmp_path)
    before = content_tag(context_data(variables))
    change(tmp_path, variables)
    after = content_tag(context_data(variables))
    assert TAG_RE.match(before) and TAG_RE.match(after), (before, after)
    assert (after != before) is moves


def test_a_folder_source_gives_its_code_files_and_leaves_a_checkouts_extras(
    tmp_path: Path,
):
    variables = _build(tmp_path)
    folder = tmp_path / "dbt"
    for name in (
        "models/team.sql",
        "profiles.yml",
        "models/__pycache__/team.py",
        "target/compiled.sql",
        "logs/run.yml",
        ".user.yml",
        "models/.team.sql",
        "notes.md",
    ):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x\n")
    variables["image_builder_context_files"] = {str(folder): "dbt"}

    assert sorted(context_data(variables)) == [
        "Dockerfile",
        "dbt/models/team.sql",
        "dbt/profiles.yml",
        "extensions.sh",
    ]


def test_a_hidden_name_in_the_context_is_refused(tmp_path: Path):
    """The `contexts` artifact drops hidden files, so the `images` job would refuse the tag."""
    variables = _build(tmp_path)
    variables["image_builder_context_files"] = {
        str(tmp_path / "app.py"): "dags/.airflowignore"
    }

    with pytest.raises(ValueError, match=re.escape("hidden name dags/.airflowignore")):
        context_data(variables)

#!/usr/bin/env python3
"""Guards k8s/image-builder's content tag — the immutable second name every build pushes.

WHY IT EXISTS. A mutable `:latest` alone can answer "is the running pod the image this commit
describes" only by reading a registry digest.
`<name>:sha-<12 hex>`, derived from the build inputs, makes that a comparison of NAMES.

The failure this file is written against is not a build that breaks — it is a tag that stays
still while the image changes. That ships a stale image behind a fresh-looking name, which is
strictly worse than the mutable tag, and it reads green throughout. So every
test below is a pair: one input that must move the tag, and the identical input that must not.

`derived.content_tag` over `image_context.context_data` is the rule under test, computed from
real files on disk.

Run: uv run pytest tests/deploy/test_image_builder_content_tag.py
"""

import re

import pytest
from renderer.renderer_lib.derived import content_tag
from renderer.builders.image_context import context_data


# The `sha-` prefix tells a content tag from `latest` and `buildcache`; the 12-hex length keeps
# the tag a legal Docker reference.
TAG_RE = re.compile(r"^sha-[0-9a-f]{12}$")


def _tag(dockerfile, context=None, context_files=None) -> str:
    """The content tag of a build with this Dockerfile and these context sources."""
    variables = {
        "role_path": str(dockerfile.parent),
        "image_builder_dockerfile": str(dockerfile),
        "image_builder_context": {str(k): v for k, v in (context or {}).items()},
        "image_builder_context_files": {
            str(k): v for k, v in (context_files or {}).items()
        },
    }
    return content_tag(context_data(variables))


def _write(tmp_path, name: str, body: str):
    path = tmp_path / name
    path.write_text(body)
    return path


@pytest.fixture
def dockerfile(tmp_path):
    return _write(tmp_path, "Dockerfile.j2", "FROM alpine:3.24\nRUN true\n")


# --- the tag itself ---------------------------------------------------------------------------


def test_the_tag_is_a_registry_safe_sha_prefix(dockerfile):
    """Non-vacuity. Every pair below compares two tags, and two empty strings compare equal."""
    tag = _tag(dockerfile)
    assert TAG_RE.match(tag), (
        f"the content tag rendered as {tag!r}, which is not `sha-` + 12 hex, the pattern "
        "that tells a content tag from `latest` and `buildcache`. A tag outside it is "
        "refused by the registry as an illegal reference or misread as an ordinary tag."
    )


def test_identical_inputs_give_the_same_tag(dockerfile, tmp_path):
    """The point of a content tag: the same bytes must not produce a new name.

    Without this, every deploy renames the image, the consumer's Deployment spec changes, and
    every workload rolls on every run — the opposite of what the build gate exists to save.
    """
    ctx = {_write(tmp_path, "extensions.sh.j2", "echo hi\n"): "extensions.sh"}
    files = {_write(tmp_path, "app.py", "print(1)\n"): "app.py"}
    assert _tag(dockerfile, ctx, files) == _tag(dockerfile, ctx, files)


def test_a_changed_dockerfile_changes_the_tag(dockerfile, tmp_path):
    before = _tag(dockerfile)
    dockerfile.write_text("FROM alpine:3.24\nRUN false\n")
    assert _tag(dockerfile) != before


def test_a_changed_context_template_changes_the_tag(dockerfile, tmp_path):
    """The `image_builder_context` arm — a template rendered into the context."""
    src = _write(tmp_path, "extensions.sh.j2", "echo hi\n")
    before = _tag(dockerfile, {src: "extensions.sh"})
    src.write_text("echo bye\n")
    assert _tag(dockerfile, {src: "extensions.sh"}) != before


def test_a_changed_context_file_changes_the_tag(dockerfile, tmp_path):
    """The `image_builder_context_files` arm, and the one most likely to be left out.

    homelab-mcp's app.py arrives this way — read as it is, because Jinja must
    not touch the PromQL braces inside it. A hash over the Dockerfile alone holds the tag still
    across an app.py rewrite, which is the stale-image-behind-a-fresh-name failure.
    """
    src = _write(tmp_path, "app.py", "print(1)\n")
    before = _tag(dockerfile, None, {src: "app.py"})
    src.write_text("print(2)\n")
    assert _tag(dockerfile, None, {src: "app.py"}) != before


def test_a_renamed_context_destination_changes_the_tag(dockerfile, tmp_path):
    """The dest is where the Dockerfile's COPY finds the file, so it is an input too."""
    src = _write(tmp_path, "extensions.sh.j2", "echo hi\n")
    assert _tag(dockerfile, {src: "extensions.sh"}) != _tag(
        dockerfile, {src: "setup.sh"}
    )


def test_a_caller_with_no_context_at_all_still_gets_a_tag(dockerfile):
    """n8n and nut pass a Dockerfile and nothing else — the empty-lookup path."""
    assert TAG_RE.match(_tag(dockerfile, {}, {}))

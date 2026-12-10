"""`task_inputs` reads a role's defaults and writes each build's context.

A check on the real tree renders it with a fresh stub file.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_task_inputs.py
"""

import re
from pathlib import Path

import pytest

from lib.repo_paths import K8S_ROLES
from renderer import shadow_diff
from renderer.builders import image_context
from renderer.renderer_lib import cluster, derived, task_inputs
from renderer.renderer_lib.context import load_stubs

# `sha-` and 12 hex digits, the shape every built image's tag takes.
TAG_RE = re.compile(r"^sha-[0-9a-f]{12}$")


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


def _ctx(role: str, stubs: dict) -> dict:
    return cluster.tag_context(K8S_ROLES / role, role, stubs)


def test_dropping_a_context_file_changes_the_tag(stubs):
    """The red half: a build input the renderer leaves out must move the tag."""
    (site,) = task_inputs.image_builder_sites(K8S_ROLES / "homelab-mcp")
    files = site.vars["image_builder_context_files"]
    assert len(files) >= 2
    dropped = task_inputs.BuildSite(
        {**site.vars, "image_builder_context_files": dict(list(files.items())[1:])},
        site.when,
    )
    ctx = _ctx("homelab-mcp", stubs)
    before = derived.content_tag(
        image_context.context_data(task_inputs.site_variables(site, ctx))
    )
    after = derived.content_tag(
        image_context.context_data(task_inputs.site_variables(dropped, ctx))
    )
    assert TAG_RE.match(before) and TAG_RE.match(after)
    assert before != after


def test_a_consumer_names_its_derived_tag(stubs):
    """The tag reaches the role default that reads it, through the second context pass."""
    tags = task_inputs.built_image_tags(K8S_ROLES / "nut", _ctx("nut", stubs))
    rendered = cluster.render_tag("nut", stubs)
    assert f"/nut:{tags['nut']}" in rendered.files["deployment.yaml"]


def test_two_sources_that_write_one_context_file_are_refused(tmp_path):
    dockerfile = tmp_path / "Dockerfile.j2"
    dockerfile.write_text("FROM alpine:3.24\n")
    (tmp_path / "a.py").write_text("a\n")
    (tmp_path / "b.py").write_text("b\n")
    variables = {
        "role_path": str(tmp_path),
        "image_builder_dockerfile": str(dockerfile),
        "image_builder_context": {},
        "image_builder_context_files": {
            str(tmp_path / "a.py"): "app.py",
            str(tmp_path / "b.py"): "app.py",
        },
    }
    with pytest.raises(ValueError, match=r"two sources write app\.py"):
        image_context.context_data(variables)


def _role(tmp_path, defaults: str | None = "---\n", tasks: str | None = None) -> Path:
    role = tmp_path / "role"
    role.mkdir()
    if defaults is not None:
        (role / "defaults").mkdir()
        (role / "defaults" / "main.yml").write_text(defaults)
    if tasks is not None:
        (role / "tasks").mkdir()
        (role / "tasks" / "main.yml").write_text(tasks)
    return role


BARE_INCLUDE = "- ansible.builtin.include_role:\n    name: k8s/image-builder\n"


def test_builds_in_defaults_are_read_in_order_with_their_when(tmp_path):
    role = _role(
        tmp_path,
        "image_builder_builds:\n"
        "  - image_builder_name: first\n"
        "  - image_builder_name: second\n"
        "    when: lever | bool\n",
    )
    assert task_inputs.image_builder_sites(role) == [
        task_inputs.BuildSite({"image_builder_name": "first"}),
        task_inputs.BuildSite({"image_builder_name": "second"}, ("lever | bool",)),
    ]


def test_render_defaults_reads_only_the_render_keys_from_defaults(tmp_path):
    role = _role(tmp_path, "manifests_rollout: demo\nmanifests_rollout_timeout: 900s\n")
    assert task_inputs.render_defaults(role) == {"manifests_rollout": "demo"}


def test_a_role_with_no_defaults_file_raises(tmp_path):
    role = _role(tmp_path, None, BARE_INCLUDE)
    with pytest.raises(ValueError, match=r"has no defaults/main\.yml"):
        task_inputs.render_defaults(role)
    with pytest.raises(ValueError, match=r"has no defaults/main\.yml"):
        task_inputs.image_builder_sites(role)

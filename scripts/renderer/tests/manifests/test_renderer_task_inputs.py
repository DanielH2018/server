"""`task_inputs` reads a role's defaults and writes each build's context.

A check on the real tree renders it with a fresh stub file.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_task_inputs.py
"""

import re
from pathlib import Path

import jinja2
import pytest

from lib.repo_paths import K8S_ROLES
from renderer import shadow_diff
from renderer.builders import image_context
from renderer.renderer_lib import cluster, derived, task_inputs
from lib import secret_store
from renderer.renderer_lib.context import load_stubs
from renderer.renderer_lib.images import render_images
from renderer.renderer_lib.placeholders import SENTINEL_PREFIX, sentinel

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


def _build_role(tmp_path: Path, dockerfile: str) -> Path:
    """A role with one build whose Dockerfile template reads `dockerfile`."""
    role = tmp_path / "role"
    (role / "defaults").mkdir(parents=True)
    (role / "defaults" / "main.yml").write_text(
        "image_builder_builds:\n"
        "  - image_builder_name: demo\n"
        "    image_builder_dockerfile: \"{{ role_path ~ '/templates/Dockerfile.j2' }}\"\n"
    )
    (role / "templates").mkdir()
    (role / "templates" / "Dockerfile.j2").write_text(dockerfile)
    return role


def test_a_build_context_template_naming_a_secret_is_refused(tmp_path):
    key = secret_store.names()[0]
    role = _build_role(tmp_path, f"FROM alpine:3.24\nARG TOKEN={{{{ {key} }}}}\n")
    ctx = {"role_path": str(role), key: "s3cret-value"}
    with pytest.raises(jinja2.UndefinedError, match=key):
        task_inputs.image_contexts(role, ctx)


def test_a_file_under_a_folder_source_is_an_input_of_the_image(tmp_path):
    role = _build_role(tmp_path, "FROM alpine:3.24\n")
    (role / "defaults" / "main.yml").write_text(
        "image_builder_builds:\n"
        "  - image_builder_name: demo\n"
        "    image_builder_context_files:\n"
        "      \"{{ role_file('files/dags') }}\": dags\n"
    )
    user = tmp_path / "user" / "defaults"
    user.mkdir(parents=True)
    (user / "main.yml").write_text("image_builder_uses: [role]\n")

    def users(path: str) -> frozenset[str]:
        return task_inputs.image_users(f"k8s/roles/role/{path}", tmp_path)

    assert users("files/dags/lib/a.py") == {"user"}
    assert users("files/dags-old/a.py") == set()


def test_the_trees_build_contexts_render_with_no_secret_in_reach_is_clean(stubs):
    secrets = {key: sentinel(key) for key in secret_store.names()}
    images = render_images({**stubs, **secrets})
    assert images
    assert not [
        f"{name}/{file}"
        for name, image in images.items()
        for file, text in image.data.items()
        if SENTINEL_PREFIX in text
    ]

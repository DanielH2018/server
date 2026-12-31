"""Render one role, or an edited copy of it, as Flux receives it, for a role's Job tests."""

import shutil
from collections.abc import Callable, Mapping
from pathlib import Path

from _helpers import copy_digest_inputs
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from lib.repo_paths import HOST_LIB_FILES
from renderer.renderer_lib import cluster
from renderer.template_filters.secret_stubs import stub_vars


def render_role(tag: str, overrides: Mapping | None = None) -> cluster.RenderedTag:
    """The stub render of `tag` from the tree, with `overrides` on top of the stubs."""
    return cluster.render_tag(tag, {**stub_vars(), **(overrides or {})})


def render_role_copy(
    tree: Path, tag: str, edit: Callable[[Path], None] | None = None
) -> cluster.RenderedTag:
    """The stub render of a copy of the role under `tree`, a scratch repository.

    The copy holds every other role's `defaults/main.yml` too, because a builder may read a pin
    there. `edit(role)` changes the copied role directory first. `render_tag` sets `role_path` to the
    copy, so a Job's lookups and digests read the copy rather than the tree.
    """
    roles = tree / "k8s" / "roles"
    shutil.copytree(K8S_ROLES / tag, roles / tag)
    for defaults in K8S_ROLES.glob("*/defaults/main.yml"):
        copied = roles / defaults.relative_to(K8S_ROLES)
        if not copied.exists():
            copied.parent.mkdir(parents=True)
            shutil.copy(defaults, copied)
    (tree / "hosts").symlink_to(HOST_LIB_FILES.parent)  # repo_file('hosts/lib/...')
    copy_digest_inputs(tree)
    if edit:
        edit(roles / tag)
    return cluster.render_tag(tag, stub_vars(), roles=roles)


def manifest_docs(texts: Mapping[str, str]) -> list[dict]:
    """Every document one rendered directory holds, its `kustomization.yaml` aside."""
    return [
        as_object(doc, name)
        for name, text in sorted(texts.items())
        if name != cluster.KUSTOMIZATION
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


def only_job(docs: list[dict]) -> dict:
    """The one Job among `docs`."""
    (job,) = [doc for doc in docs if doc["kind"] == "Job"]
    return job


def env_of(job: dict) -> dict[str, str]:
    """The env of `job`'s one container, each value by name."""
    (container,) = job["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e.get("value") for e in container["env"]}

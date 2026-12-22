#!/usr/bin/env python3
"""Every in-cluster-built image pin names the content tag, not the mutable `:latest` alias.

WHY THIS EXISTS. Every image a role builds has an immutable `sha-<12 hex>` content tag hashed
over its k8s/image-builder build context, which `workload.built_image` puts in the ref. A
builder that spells the ref out by hand can render `:latest`, and nothing says so — the
Deployment spec stops describing which bytes the pod runs, which is the whole point of the
content tag.

Run: uv run pytest tests/k8s/flux/test_built_images_name_the_content_tag.py
"""

import re

from _helpers import K8S_ROLES
from _role_census import role_dirs
from _k8s_render import pod_spec, rendered_docs
from renderer.renderer_lib.images import GHCR
from renderer.renderer_lib.task_inputs import image_builder_sites

_POD_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"})

_BUILT_PREFIX = f"{GHCR}/"

_CONTENT_TAG_RE = re.compile(r"^sha-[0-9a-f]{12}$")


KNOWN_BUILT_IMAGES = frozenset(
    {
        "airflow",
        "code-server",
        "homelab-mcp",
        "ical-proxy",
        "karakeep",
        "n8n",
        "n8n-runners",
        "nut",
        "pi-peer-backup",
        "valheim",
    }
)


def built_image_names() -> set[str]:
    """Every image name a k8s role hands k8s/image-builder."""
    return {
        str(site.vars["image_builder_name"])
        for role in role_dirs(K8S_ROLES)
        for site in image_builder_sites(role)
    }


def built_image_refs(docs) -> list[tuple[str, str, str]]:
    """`(role, template, image ref)` for every container running an image-builder image."""
    names = built_image_names()
    found = []
    for role, tpl, doc in docs:
        if doc.get("kind") not in _POD_KINDS:
            continue
        pod = pod_spec(doc)
        for key in ("initContainers", "containers"):
            for container in pod.get(key) or []:
                image = str(container.get("image", ""))
                if not image.startswith(_BUILT_PREFIX):
                    continue
                # GHCR holds images that image-builder does not build, and they have no
                # content tag.
                if image.rsplit("/", 1)[-1].rsplit(":", 1)[0] not in names:
                    continue
                found.append((role, tpl, image))
    return found


def offenders(docs) -> list[str]:
    """`role/template: ref` for every built-image ref whose tag is not a content tag."""
    return [
        f"{role}/{tpl}: {image}"
        for role, tpl, image in built_image_refs(docs)
        if not _CONTENT_TAG_RE.match(image.rsplit(":", 1)[-1])
    ]


def test_every_built_image_pin_names_the_content_tag():
    refs = built_image_refs(rendered_docs())
    rendered = {image.rsplit("/", 1)[-1].rsplit(":", 1)[0] for _, _, image in refs}
    assert rendered >= KNOWN_BUILT_IMAGES, (
        "a built image stopped rendering into any manifest, so this guard no longer covers it: "
        f"{sorted(KNOWN_BUILT_IMAGES - rendered)}"
    )

    bad = offenders(rendered_docs())
    assert not bad, (
        "an in-cluster-built image is pinned to the mutable `:latest` alias. Take the ref "
        "from `workload.built_image`, so the Deployment spec names the bytes the pod runs. "
        "Offending pins: " + ", ".join(bad)
    )


def _doc(image: str) -> tuple[str, str, dict]:
    return (
        "r",
        "deployment.yaml.j2",
        {
            "kind": "Deployment",
            "spec": {
                "template": {"spec": {"containers": [{"name": "app", "image": image}]}}
            },
        },
    )


def test_a_built_image_naming_a_content_tag_is_clean():
    assert offenders([_doc(f"{GHCR}/nut:sha-0123456789ab")]) == []


def test_a_built_image_still_on_the_mutable_alias_is_flagged():
    assert offenders([_doc(f"{GHCR}/nut:latest")]) == [
        f"r/deployment.yaml.j2: {GHCR}/nut:latest"
    ]


def test_a_ghcr_image_nothing_builds_is_out_of_scope():
    assert offenders([_doc(f"{GHCR}/selftest:probe")]) == []


def test_an_upstream_image_is_out_of_scope():
    assert offenders([_doc("docker.io/library/alpine:3.24")]) == []

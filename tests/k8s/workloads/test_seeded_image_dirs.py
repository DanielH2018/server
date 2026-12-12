"""A read-only container's writable image trees are emptyDirs seeded from that image.

`scripts/renderer/builders/workload.py:seed_from_image_init` copies each tree into the emptyDir
the app then mounts over it. A seed from another image, or a mount at another path, leaves the
app reading an empty directory.
"""

import re

import pytest

from _k8s_render import rendered_role_docs

# role, Deployment, app container, seed init container
SEEDED = (
    ("speedtest", "speedtest", "speedtest", "seed-laravel-dirs"),
    ("freshrss", "freshrss", "freshrss", "seed-app-www"),
)


def _pod(role: str, deployment: str) -> dict:
    [doc] = [
        doc
        for _, _, doc in rendered_role_docs(role)
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == deployment
    ]
    return doc["spec"]["template"]["spec"]


def _named(containers: list[dict], name: str) -> dict:
    [container] = [c for c in containers if c["name"] == name]
    return container


@pytest.mark.parametrize(("role", "deployment", "app", "seed"), SEEDED)
def test_a_seed_fills_each_tree_the_app_mounts_from_the_app_image(
    role, deployment, app, seed
):
    pod = _pod(role, deployment)
    app_container = _named(pod["containers"], app)
    seed_container = _named(pod["initContainers"], seed)
    copies = {
        volume: path
        for path, volume in re.findall(
            r"cp -R (\S+)/\. /seed/(\S+)/", seed_container["command"][-1]
        )
    }
    mounts = {m["name"]: m["mountPath"] for m in app_container["volumeMounts"]}
    empty_dirs = {v["name"] for v in pod["volumes"] if "emptyDir" in v}

    assert seed_container["image"] == app_container["image"]
    assert app_container["securityContext"]["readOnlyRootFilesystem"] is True
    assert copies
    for volume, path in copies.items():
        assert volume in empty_dirs
        assert mounts[volume] == path


def test_freshrss_config_check_reads_the_volume_as_the_uid_that_owns_it():
    pod = _pod("freshrss", "freshrss")
    check = _named(pod["initContainers"], "config-check")["securityContext"]
    app_env = {
        e["name"]: e.get("value") for e in _named(pod["containers"], "freshrss")["env"]
    }

    # On a read-only root the LSIO init leaves abc at the image's 911 and chowns /config to it.
    assert app_env["S6_READ_ONLY_ROOT"] == "1"
    assert (check["runAsUser"], check["runAsGroup"]) == (911, 911)

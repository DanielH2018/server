"""A read-only container's writable image trees are emptyDirs seeded from that image.

`scripts/renderer/builders/workload.py:seed_from_image_init` copies each tree into the emptyDir
the app then mounts over it. A seed from another image, or a mount at another path, leaves the
app reading an empty directory. After a node crash the same pod runs its seed again, over what
the app did to the first copy.
"""

import pytest

from _k8s_render import rendered_role_docs
from lib.proc_testing import run

# role, Deployment, app container, seed init container
SEEDED = (
    ("speedtest", "speedtest", "speedtest", "seed-laravel-dirs"),
    ("freshrss", "freshrss", "freshrss", "seed-app-www"),
    ("prowlarr", "flaresolverr", "flaresolverr", "seed-app"),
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
    trees = seed_container["command"][4:]
    copies = dict(zip(trees[1::2], trees[0::2], strict=True))
    mounts = {m["name"]: m["mountPath"] for m in app_container["volumeMounts"]}
    empty_dirs = {v["name"] for v in pod["volumes"] if "emptyDir" in v}

    assert seed_container["image"] == app_container["image"]
    assert app_container["securityContext"]["readOnlyRootFilesystem"] is True
    assert copies
    for volume, path in copies.items():
        assert volume in empty_dirs
        assert mounts[volume] == path


def test_a_seed_that_finished_leaves_the_app_changes_in_place(tmp_path):
    """The first copy fills the volume, and the second run exits 0 and copies nothing.

    FreshRSS's init replaces a copied directory with a link, which a second `cp -R` refuses.
    """
    pod = _pod("freshrss", "freshrss")
    seed = _named(pod["initContainers"], "seed-app-www")["command"]
    image, volumes = tmp_path / "image", tmp_path / "seed"
    (image / "data").mkdir(parents=True)
    (image / "data" / "file").write_text("from the image")
    (volumes / "v").mkdir(parents=True)
    *shell, script, name = seed[:4]
    script = script.replace("/seed/", f"{volumes}/")
    command = [*shell, script, name, str(image), "v"]

    run(command, check=True)
    assert (volumes / "v" / "data" / "file").read_text() == "from the image"

    (volumes / "v" / "data").rename(tmp_path / "persistent")
    (volumes / "v" / "data").symlink_to(tmp_path / "persistent")
    run(command, check=True)
    assert (volumes / "v" / "data").is_symlink()

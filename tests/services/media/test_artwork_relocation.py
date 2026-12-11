"""Re-fetchable artwork lives on media-data, which nothing backs up, not on a config claim.

Lidarr's album covers and Jellyfin's cast photos are re-downloaded from their providers. On a
Longhorn config claim they cost B2 storage in every retained weekly backup, so an init
container moves them once and the app mounts the new home over the old path. A builder role
takes it from `scripts/renderer/builders/workload.py:relocate_dir_init`, and a template role
from `k8s/templates/relocate-dir.yml.j2`.
"""

from pathlib import Path
from typing import NamedTuple

import pytest

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import run


class Relocation(NamedTuple):
    role: str
    container: str
    init: str
    path: str
    manifest: str


RELOCATIONS = (
    Relocation(
        "lidarr",
        "lidarr",
        "relocate-mediacover",
        "/config/MediaCover",
        "deployment.yaml",
    ),
    Relocation(
        "jellyfin",
        "jellyfin",
        "relocate-people",
        "/config/data/metadata/People",
        "deployment.yaml.j2",
    ),
)


def _pod(case: Relocation) -> dict:
    docs: list[dict] = [
        as_object(d, f"{case.role} {case.manifest}")
        for d in yaml_fast.safe_load_all(render_role_template(case.role, case.manifest))
        if d
    ]
    [deployment] = [d for d in docs if d.get("kind") == "Deployment"]
    return deployment["spec"]["template"]["spec"]


def _init(case: Relocation) -> dict:
    [init] = [c for c in _pod(case)["initContainers"] if c["name"] == case.init]
    return init


def _run(script: str) -> None:
    run(["sh", "-ceu", script], check=True)


@pytest.mark.parametrize("case", RELOCATIONS, ids=lambda c: c.role)
def test_the_app_mounts_the_moved_directory_over_its_old_path(case: Relocation):
    pod = _pod(case)
    [app] = [c for c in pod["containers"] if c["name"] == case.container]
    [mount] = [m for m in app["volumeMounts"] if m["mountPath"] == case.path]
    assert mount["name"] == "media"
    assert not mount.get("readOnly"), "the app writes new artwork here"
    script = _init(case)["command"][-1]
    assert f'src="{case.path}"' in script
    assert f'dest="/media-root/{mount["subPath"]}"' in script
    claims = {
        v["name"]: v["persistentVolumeClaim"]["claimName"]
        for v in pod["volumes"]
        if "persistentVolumeClaim" in v
    }
    assert claims["media"] == "media-data"


def test_the_first_start_moves_the_files_and_a_restart_keeps_them(tmp_path: Path):
    case = RELOCATIONS[0]
    src = tmp_path / "config" / "MediaCover"
    (src / "Albums").mkdir(parents=True)
    (src / "Albums" / "cover.jpg").write_bytes(b"jpeg")
    media_root = tmp_path / "media"
    media_root.mkdir()
    script = (
        _init(case)["command"][-1]
        .replace(case.path, str(src))
        .replace("/media-root/", f"{media_root}/")
    )

    _run(script)
    moved = media_root / "artwork" / "lidarr-mediacover" / "Albums" / "cover.jpg"
    assert moved.read_bytes() == b"jpeg"
    assert not src.exists()

    # On a restart the runtime has left an empty mountpoint where the directory was.
    src.mkdir()
    _run(script)
    assert moved.read_bytes() == b"jpeg"

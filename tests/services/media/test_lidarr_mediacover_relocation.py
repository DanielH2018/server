"""Lidarr's MediaCover lives on media-data, which nothing backs up, not on its config claim.

The covers are re-fetchable album art. On the Longhorn config claim they cost B2 storage in
every retained weekly backup, so an init container moves them once and the app mounts the new
home over the old path.
"""

from pathlib import Path

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.proc_testing import run


def _pod() -> dict:
    [deployment] = [
        d
        for d in yaml_fast.safe_load_all(
            render_role_template("lidarr", "deployment.yaml.j2")
        )
        if d
    ]
    return deployment["spec"]["template"]["spec"]


def _relocate_script(src: Path, media_root: Path) -> str:
    [init] = [c for c in _pod()["initContainers"] if c["name"] == "relocate-mediacover"]
    script = init["command"][-1]
    return script.replace("/config/MediaCover", str(src)).replace(
        "/media-root/", f"{media_root}/"
    )


def _run(script: str) -> None:
    run(["sh", "-ceu", script], check=True)


def test_the_app_mounts_the_moved_directory_over_its_old_path():
    pod = _pod()
    [lidarr] = [c for c in pod["containers"] if c["name"] == "lidarr"]
    [cover_mount] = [
        m for m in lidarr["volumeMounts"] if m["mountPath"] == "/config/MediaCover"
    ]
    [init] = [c for c in pod["initContainers"] if c["name"] == "relocate-mediacover"]
    assert cover_mount["name"] == "media"
    assert f'dest="/media-root/{cover_mount["subPath"]}"' in init["command"][-1]
    claims = {
        v["name"]: v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"]
    }
    assert claims["media"] == "media-data"


def test_the_first_start_moves_the_covers_and_a_restart_keeps_them(tmp_path: Path):
    src = tmp_path / "config" / "MediaCover"
    (src / "Albums").mkdir(parents=True)
    (src / "Albums" / "cover.jpg").write_bytes(b"jpeg")
    media_root = tmp_path / "media"
    media_root.mkdir()
    script = _relocate_script(src, media_root)

    _run(script)
    moved = media_root / "artwork" / "lidarr-mediacover" / "Albums" / "cover.jpg"
    assert moved.read_bytes() == b"jpeg"
    assert not src.exists()

    # On a restart the runtime has left an empty mountpoint where the directory was.
    src.mkdir()
    _run(script)
    assert moved.read_bytes() == b"jpeg"

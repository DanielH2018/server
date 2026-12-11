"""`slskd_k8s_share_library` is the one switch that shares the music library with Soulseek.

On, slskd shares a read-only mount of media/music; off, it shares nothing and mounts nothing of
the library. The library mount is read-only either way, so slskd can never alter what it shares.
"""

import pytest

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def _slskd_container(share: bool) -> dict:
    deployments: list[dict] = [
        as_object(d, "slskd deployment.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template(
                "slskd", "deployment.yaml", {"slskd_k8s_share_library": share}
            )
        )
        if d
    ]
    [deployment] = deployments
    [slskd] = [
        c
        for c in deployment["spec"]["template"]["spec"]["containers"]
        if c["name"] == "slskd"
    ]
    return slskd


def _shared_dirs(container: dict) -> list[str]:
    return [e["value"] for e in container["env"] if e["name"] == "SLSKD_SHARED_DIR"]


def _library_mounts(container: dict) -> list[dict]:
    return [m for m in container["volumeMounts"] if m.get("subPath") == "media/music"]


def test_sharing_on_shares_a_read_only_music_mount():
    slskd = _slskd_container(share=True)
    assert _shared_dirs(slskd) == ["/music"]
    [mount] = _library_mounts(slskd)
    assert mount["mountPath"] == "/music"
    assert mount["readOnly"] is True


def test_sharing_off_shares_and_mounts_nothing_of_the_library():
    slskd = _slskd_container(share=False)
    assert _shared_dirs(slskd) == []
    assert _library_mounts(slskd) == []


@pytest.mark.parametrize("share", [True, False])
def test_slskd_never_mounts_the_whole_media_volume(share):
    """Downloads need torrents/ alone; the library is never writable from this pod."""
    slskd = _slskd_container(share)
    media = [m for m in slskd["volumeMounts"] if m["name"] == "media"]
    assert all(m.get("subPath") for m in media), media

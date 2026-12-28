"""Re-fetchable artwork lives on media-data, which nothing backs up, not on a config claim.

Lidarr's album covers and Jellyfin's cast photos are re-downloaded from their providers. On a
Longhorn config claim they cost B2 storage in every retained weekly backup, so each app mounts a
`media-data` folder over the path it writes them to.

Run: uv run pytest tests/services/media/test_artwork_relocation.py
"""

import pytest

from _k8s_render import pod_spec, rendered_role_docs


def _pod(role: str) -> dict:
    [deployment] = [
        doc
        for _role, _tpl, doc in rendered_role_docs(role)
        if doc["kind"] == "Deployment"
    ]
    return pod_spec(deployment)


def _media_mounts(container: dict) -> list[dict]:
    return [m for m in container.get("volumeMounts", []) if m["name"] == "media"]


@pytest.mark.parametrize(
    ("role", "path"),
    [("lidarr", "/config/MediaCover"), ("jellyfin", "/config/data/metadata/People")],
)
def test_the_app_writes_its_artwork_to_the_media_volume(role: str, path: str):
    pod = _pod(role)
    [app] = [c for c in pod["containers"] if c["name"] == role]
    [mount] = [m for m in _media_mounts(app) if m["mountPath"] == path]
    assert mount["subPath"].startswith("artwork/")
    assert not mount.get("readOnly"), "the app writes new artwork here"
    [media] = [v for v in pod["volumes"] if v["name"] == "media"]
    assert media["persistentVolumeClaim"]["claimName"] == "media-data"


def _wider_init_mounts(pod: dict, app: str) -> list[str]:
    """The init containers that mount the media volume in a way the app's container does not."""
    [container] = [c for c in pod["containers"] if c["name"] == app]
    allowed = [
        (m.get("subPath"), m.get("readOnly", False)) for m in _media_mounts(container)
    ]
    return [
        init["name"]
        for init in pod.get("initContainers", [])
        for m in _media_mounts(init)
        if (m.get("subPath"), m.get("readOnly", False)) not in allowed
    ]


def test_no_jellyfin_init_container_mounts_more_media_than_jellyfin():
    pod = _pod("jellyfin")
    assert pod["initContainers"]
    assert _wider_init_mounts(pod, "jellyfin") == []


def test_an_init_container_with_the_whole_media_volume_is_reported():
    media = {"name": "media", "mountPath": "/data"}
    pod = {
        "initContainers": [
            {"name": "narrow", "volumeMounts": [{**media, "subPath": "artwork"}]},
            {"name": "whole", "volumeMounts": [media]},
        ],
        "containers": [
            {"name": "app", "volumeMounts": [{**media, "subPath": "artwork"}]}
        ],
    }
    assert _wider_init_mounts(pod, "app") == ["whole"]

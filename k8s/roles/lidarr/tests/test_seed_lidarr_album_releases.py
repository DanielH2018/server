"""The seed Job's album releases: each listed album comes to track only its declared release.

Run: uv run pytest k8s/roles/lidarr/tests/test_seed_lidarr_album_releases.py
"""

import pytest

import seed_lidarr_quality_profiles as seed
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES

DEFAULTS: dict = as_object(
    yaml_fast.safe_load((K8S_ROLES / "lidarr/defaults/main.yml").read_text()),
    "lidarr defaults/main.yml",
)
ALBUM_RELEASES: list[dict] = DEFAULTS["lidarr_album_releases"]


def _album(album_id: int, spec: dict) -> dict:
    """A library album tracking a deluxe edition, with the declared release unmonitored."""
    return {
        "id": album_id,
        "title": spec["title"],
        "foreignAlbumId": spec["album"],
        "monitored": True,
        "releases": [
            {"id": 1, "foreignReleaseId": f"deluxe-{album_id}", "monitored": True},
            {"id": 2, "foreignReleaseId": spec["release"], "monitored": False},
        ],
    }


def test_an_album_comes_to_track_only_its_declared_release() -> None:
    # fact: k8s/roles/lidarr/CLAUDE.md#The seed Job owns the quality and release profiles, and Lidarr has no Opus tier by the operator's ruling
    spec = ALBUM_RELEASES[0]
    body = seed.declared_album(_album(7, spec), spec["release"])
    monitored = [r["foreignReleaseId"] for r in body["releases"] if r["monitored"]]
    assert monitored == [spec["release"]]
    assert body["monitored"] is True


def test_a_release_the_album_does_not_carry_fails_the_run() -> None:
    with pytest.raises(seed.SeedError, match="carries no release"):
        seed.declared_album(_album(7, ALBUM_RELEASES[0]), "not-a-release")

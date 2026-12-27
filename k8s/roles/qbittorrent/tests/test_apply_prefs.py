"""The preference values `desired_prefs.py` declares, which the prefs Job applies."""

import fnmatch

import apply_prefs
import desired_prefs
import pytest


def _int_pref(key: str) -> int:
    value = apply_prefs.DESIRED[key]
    assert isinstance(value, int)
    return value


@pytest.mark.parametrize(
    ("filename", "excluded"),
    [
        # The three fake-episode shapes indexers served.
        ("isooy2.exe", True),
        ("VisionQuest S01E05 Firewall 1080p WEB H264-EZTV.7z", True),
        ("[SubsPlease] Kimetsu no Yaiba - 05 (1080p) [57D14100].iso", True),
        ("Setup.EXE", True),
        # RAR volumes: nothing in the stack unpacks them, so they cannot be imported.
        ("show.s01e05.rar", True),
        ("show.s01e05.r00", True),
        ("show.s01e05.r17", True),
        # What a real release carries must still download.
        ("Show.S01E05.rmvb", False),
        ("Show.S01E05.1080p.WEB.H264-GRP.mkv", False),
        ("Show.S01E05.1080p.WEB.H264-GRP.mp4", False),
        ("[shincaps] Show - 12 (AT-X 1440x1080 MPEG2 AAC).ts", False),
        ("Show.S01E05.en.srt", False),
        ("Show.S01E05.ass", False),
        ("show.s01e05.nfo", False),
    ],
)
def test_excluded_file_names_skip_fakes_and_keep_real_releases(
    filename: str, excluded: bool
) -> None:
    # fact: k8s/roles/qbittorrent/CLAUDE.md#Throughput settings live on the PVC, not in this role
    assert apply_prefs.DESIRED["excluded_file_names_enabled"] is True
    patterns = desired_prefs.EXCLUDED_FILE_NAMES
    matched = any(fnmatch.fnmatchcase(filename.lower(), p.lower()) for p in patterns)
    assert matched is excluded


def test_a_dead_swarm_does_not_hold_a_download_slot() -> None:
    # fact: k8s/roles/qbittorrent/CLAUDE.md#Throughput settings live on the PVC, not in this role
    assert apply_prefs.DESIRED["dont_count_slow_torrents"] is True
    assert _int_pref("max_active_torrents") >= 4 * _int_pref("max_active_downloads")


def test_a_finished_torrent_does_not_seed() -> None:
    # fact: k8s/roles/qbittorrent/CLAUDE.md#Throughput settings live on the PVC, not in this role
    assert apply_prefs.DESIRED["max_ratio_enabled"] is True
    assert _int_pref("max_ratio") == 0
    assert _int_pref("max_active_uploads") == 0

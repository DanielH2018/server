from datetime import UTC, datetime

from dev.backprop_lib import autofix_signal
from dev.backprop_lib.autofix_signal import ARR_QUEUE, DEAD_TORRENT, FAILED_IMPORT

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()
CITES = {
    ARR_QUEUE: "k8s/roles/autofix-bridge/files/autofix.py:144",
    DEAD_TORRENT: "k8s/roles/autofix-bridge/files/lidarr_stalls.py:78",
    FAILED_IMPORT: "k8s/roles/autofix-bridge/files/lidarr_imports.py:317",
}


def test_reasons_that_differ_only_by_release_and_episode_count_as_one():
    counts = {
        (
            "Sonarr",
            "Episode 1x08 was not found in the grabbed release: [Raws] Show S2E08",
        ): 6,
        (
            "Sonarr",
            "Episode 2x11 was not found in the grabbed release: [Other] Show S2E11",
        ): 4,
    }
    gaps = autofix_signal.find_gaps(counts, NOW, CITES)
    assert [(g.name, g.count, g.cite) for g in gaps] == [
        ("Episode NxN was not found in the grabbed release", 10, CITES[ARR_QUEUE])
    ]


def test_a_reason_under_its_action_budget_is_not_a_gap():
    counts = {("Sonarr", "Episode has a TBA title and recently aired"): 9}
    assert autofix_signal.find_gaps(counts, NOW, CITES) == []


def test_a_lidarr_dead_torrent_reason_cites_the_stall_actuator():
    counts = {
        ("Lidarr", "metaDL, 0%, running 2.2h, no data for 2.2h"): 17,
        ("Lidarr", "metaDL, 0%, running 2.2h, no data for 2.8h"): 2,
    }
    [gap] = autofix_signal.find_gaps(counts, NOW, CITES)
    assert gap.name == "metaDL, N%, running N.Nh, no data for N.Nh"
    assert gap.cite == CITES[DEAD_TORRENT]
    assert "Lidarr/Lidarr#6190" in gap.detail
    assert "Sonarr or Radarr setting" not in gap.detail


def test_a_lidarr_failed_import_reason_cites_the_import_actuator():
    counts = {("Lidarr", "no release fits its 9 matched files"): 10}
    [gap] = autofix_signal.find_gaps(counts, NOW, CITES)
    assert gap.cite == CITES[FAILED_IMPORT]

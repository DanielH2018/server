from datetime import UTC, datetime

import pytest

from dev.backprop_lib import autofix_signal, register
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
    counts = {("Lidarr", "metaDL, 0%, running 2.2h, no data for 2.2h"): 17}
    [gap] = autofix_signal.find_gaps(counts, NOW, CITES)
    assert gap.cite == CITES[DEAD_TORRENT]


def test_a_week_with_no_bridge_log_line_is_unreadable_not_free_of_gaps():
    counts = {(): {(): 0}, ("app", "reason"): {}}
    with pytest.raises(autofix_signal.Unreadable):
        autofix_signal.read_counts(NOW, lambda *args: counts[args[-1]])


@pytest.mark.parametrize(
    ("closed", "kind"), [("2026-11-30", "held"), ("2026-11-24", "regression")]
)
def test_a_fix_is_judged_only_once_the_whole_window_lies_after_it(closed, kind):
    """The read is one count for the window, so it cannot say which side of a fix each lies."""
    counts = {("Lidarr", "metaDL, 0%, running 2.2h, no data for 2.2h"): 17}
    [gap] = autofix_signal.find_gaps(counts, NOW, CITES)
    issue = register.Issue(1, gap.title, "fixed", closed)
    assert register.decide(gap, [issue]).kind == kind

from datetime import UTC, datetime

from dev.backprop_lib import autofix_signal

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()
CITE = "k8s/roles/autofix-bridge/files/autofix.py:144"


def test_reasons_that_differ_only_by_release_and_episode_count_as_one():
    counts = {
        "Episode 1x08 was not found in the grabbed release: [Raws] Show S2E08": 6,
        "Episode 2x11 was not found in the grabbed release: [Other] Show S2E11": 4,
    }
    gaps = autofix_signal.find_gaps(counts, NOW, CITE)
    assert [(g.name, g.count, g.cite) for g in gaps] == [
        ("Episode NxN was not found in the grabbed release", 10, CITE)
    ]


def test_a_reason_under_its_action_budget_is_not_a_gap():
    counts = {"Episode has a TBA title and recently aired": 9}
    assert autofix_signal.find_gaps(counts, NOW, CITE) == []

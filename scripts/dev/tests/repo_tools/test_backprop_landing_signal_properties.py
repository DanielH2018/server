"""`landing_signal.find_gaps` and `counted_notes` over generated landing windows.

A landing whose cause is in `NOT_FAILURE_CAUSES` ended on a hold or on the PR itself, so adding
any number of them to a window never changes which verdicts are gaps or how many PRs each
counts, and the notes never name one as counted. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/repo_tools/test_backprop_landing_signal_properties.py
"""

from dataclasses import replace
from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.outcome import CAUSES, Verdict
from dev.backprop_lib import landing_signal
from dev.backprop_lib.landing_signal import Landing

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()
_VERDICT = st.sampled_from(sorted(Verdict))
_AGE = st.floats(min_value=0, max_value=10 * 86400)
_COUNTED_CAUSE = st.sampled_from(
    ["", *sorted(CAUSES - landing_signal.NOT_FAILURE_CAUSES)]
)
_EXCLUDED_CAUSE = st.sampled_from(sorted(landing_signal.NOT_FAILURE_CAUSES))


def _landings(cause, first_pr):
    return st.lists(st.tuples(_VERDICT, _AGE, cause), max_size=12).map(
        lambda rows: [
            Landing(
                str(first_pr + i), NOW - age, 1, f"VERDICT: {verdict} (x)", "h", cause
            )
            for i, (verdict, age, cause) in enumerate(rows)
        ]
    )


def _shape(gaps):
    return [(g.name, g.count) for g in gaps]


@given(counted=_landings(_COUNTED_CAUSE, 1), excluded=_landings(_EXCLUDED_CAUSE, 1000))
def test_landings_with_an_excluded_cause_never_change_the_gaps(counted, excluded):
    alone = landing_signal.find_gaps(counted, NOW)
    mixed = landing_signal.find_gaps(counted + excluded, NOW)
    assert _shape(mixed) == _shape(alone)


@given(excluded=_landings(_EXCLUDED_CAUSE, 1))
def test_a_window_of_only_excluded_causes_has_no_gap(excluded):
    assert landing_signal.find_gaps(excluded, NOW) == []


@given(rows=_landings(_COUNTED_CAUSE, 1))
def test_exit_75_leaves_out_a_refusal_and_nothing_else(rows):
    gave_up = [replace(r, rc=75) for r in rows]
    counted = [r for r in rows if r.verdict != Verdict.REFUSED]
    assert _shape(landing_signal.find_gaps(gave_up, NOW)) == _shape(
        landing_signal.find_gaps(counted, NOW)
    )


def _named_prs(notes):
    return {
        pr.strip().lstrip("#")
        for line in notes
        if line.startswith("landing-")
        for pr in line.split(" counts ", 1)[1].split(",")
    }


@given(counted=_landings(_COUNTED_CAUSE, 1), excluded=_landings(_EXCLUDED_CAUSE, 1000))
def test_the_notes_name_exactly_the_prs_the_gaps_count(counted, excluded):
    named = _named_prs(landing_signal.counted_notes(counted + excluded, NOW))
    gaps = landing_signal.find_gaps(counted + excluded, NOW)
    assert len(named) == sum(g.count for g in gaps)
    assert named.isdisjoint(r.pr for r in excluded)

"""Which merged landings a later deploy settles, over drawn verdicts, causes and gate readings.

The status is land_lib's own `--status` read of an empty line, parsed by the daemon, so the
causes and `next` actions the rule matches come from their owner. The oracle reads the drawn
numbers, never `Prod`. The property tests run under the profile `tests/hypothesis_profiles.py`
loads.

Run: uv run pytest hosts/components/deploy-ui/tests/test_deploy_ui_changes_properties.py
"""

import json
from dataclasses import asdict

import pytest
from deploy_tools.land_lib import land_status
from deploy_tools.land_lib.outcome import (
    PROMOTION_CAUSES,
    Cause,
    Next,
    Verdict,
    next_action,
)
from hypothesis import given
from hypothesis import strategies as st

from deploy_ui_lib import deploy_ui_changes as changes
from deploy_ui_lib import deploy_ui_states as states
from deploy_ui_lib.deploy_ui_gates import Gates, GreenRun, Hold, MasterCI, Prod

NOW = 1_764_300_000.0
_AGO = st.integers(min_value=0, max_value=7200)
# A run that passed, as (seconds since its push, seconds since it went green); it goes green
# after its push.
_RUN = st.tuples(_AGO, _AGO).map(lambda t: (max(t), min(t)))
# A landing, as (seconds since its merge, seconds since it ended); it ends after its merge.
_LANDING = st.tuples(_AGO, _AGO).map(lambda t: (max(t), min(t)))


@pytest.fixture(scope="module")
def status(tmp_path_factory) -> states.Status:
    found = land_status.read(tmp_path_factory.mktemp("run_lock"), "daniel-box", NOW)
    return states.Status.parse(json.loads(json.dumps(asdict(found))))


def _place(
    status: states.Status,
    verdict: str,
    cause: str,
    landing: tuple[int, int],
    lag: int | None,
    runs: list[tuple[int, int]],
) -> changes.Place:
    merged_ago, ago = landing
    action = next_action(verdict, cause, 1) or ""
    record = states.Ended(
        "71",
        "daniel-box",
        "verdict",
        verdict,
        NOW - ago,
        cause,
        frozenset({"a"}),
        action,
        NOW - merged_ago,
    )
    prod = Prod(
        None if lag is None else NOW - lag,
        tuple(GreenRun(NOW - pushed, NOW - green) for pushed, green in runs),
    )
    return changes._ended_place(record, status, changes.MERGED, prod)


@given(
    verdict=st.sampled_from(sorted(Verdict)),
    cause=st.sampled_from(["", *sorted(Cause)]),
    landing=_LANDING,
    lag=st.none() | _AGO,
    runs=st.lists(_RUN, max_size=3),
)
def test_a_promotion_clears_only_a_landing_whose_commit_it_deployed(
    status, verdict, cause, landing, lag, runs
):
    place = _place(status, verdict, cause, landing, lag, runs)
    action = next_action(verdict, cause, 1)
    if action is Next.DONE or not place.finished:
        return
    assert lag is not None
    merged_ago, ago = landing
    covered = ago > lag
    pushed_later = any(pushed < merged_ago and green > lag for pushed, green in runs)
    assert (cause in PROMOTION_CAUSES and covered) or (
        action is Next.WAIT_LANDING_CLEAR and pushed_later
    )


@given(landing=_LANDING, runs=st.lists(_RUN, max_size=3))
def test_a_ci_red_landing_clears_once_prod_holds_a_commit_pushed_after_its_merge(
    status, landing, runs
):
    lag = 0
    place = _place(status, Verdict.CI_RED, "", landing, lag, runs)
    merged_ago = landing[0]
    promoted = [green > lag for pushed, green in runs if pushed < merged_ago]
    assert place.needs_action is not any(promoted)


@given(read_ago=_AGO, lag=_AGO, landing=_LANDING, runs=st.lists(_RUN, max_size=3))
def test_a_commit_that_went_green_after_the_exporters_read_never_clears_a_ci_red_landing(
    status, read_ago, lag, landing, runs
):
    answer = {
        "data": {
            "result": [
                {"metric": {"__name__": f"homelab_deploy_{name}"}, "value": [NOW, v]}
                for name, v in (
                    ("hold_active", "0"),
                    ("unpromoted_age_seconds", str(lag)),
                    ("read_timestamp_seconds", str(NOW - read_ago)),
                )
            ]
        }
    }
    green_runs = tuple(GreenRun(NOW - pushed, NOW - green) for pushed, green in runs)
    master = MasterCI("green", "ok", "", "", green_runs)
    prod = Gates(Hold.parse(json.dumps(answer)), "", master, "").prod()
    merged_ago, ago = landing
    record = states.Ended(
        "74",
        "daniel-box",
        "verdict",
        Verdict.CI_RED,
        NOW - ago,
        "",
        frozenset({"a"}),
        next_action(Verdict.CI_RED, "", 1) or "",
        NOW - merged_ago,
    )
    place = changes._ended_place(record, status, changes.MERGED, prod)
    held = [g > read_ago + lag for p, g in runs if p < merged_ago]
    assert place.needs_action is not any(held)

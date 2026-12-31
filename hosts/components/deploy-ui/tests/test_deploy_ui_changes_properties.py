"""Which merged landings a later deploy settles, over drawn verdicts, causes and gate readings.

The status is land_lib's own `--status` read of an empty line, parsed by the daemon, so the
causes and `next` actions the rule matches come from their owner. The oracle reads the drawn
numbers, never `Prod`. The property tests run under the profile `tests/hypothesis_profiles.py`
loads.

Run: uv run pytest hosts/components/deploy-ui/tests/test_deploy_ui_changes_properties.py
"""

import json
from dataclasses import asdict, replace

import pytest
from deploy_tools.land_lib import land_status
from deploy_tools.land_lib.outcome import (
    PROMOTION_CAUSES,
    SOAK_CAUSES,
    Cause,
    Next,
    Verdict,
    next_action,
)
from hypothesis import example, given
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
    prod: Prod,
) -> changes.Place:
    """Where a merged PR's ended `landing` stands while `prod` reads so."""
    merged_ago, ago = landing
    record = states.Ended(
        "71",
        "daniel-box",
        "verdict",
        verdict,
        NOW - ago,
        cause,
        frozenset({"a"}),
        next_action(verdict, cause, 1) or "",
        NOW - merged_ago,
    )
    return changes._ended_place(record, status, changes.MERGED, prod, {})


def _green(runs: list[tuple[int, int]]) -> tuple[GreenRun, ...]:
    return tuple(GreenRun(NOW - pushed, NOW - green) for pushed, green in runs)


def _read_prod(runs: list[tuple[int, int]], **series: float) -> Prod:
    """`Prod` as the gates read it from Prometheus' answer of `series`, by metric suffix."""
    result = [
        {"metric": {"__name__": f"homelab_deploy_{name}"}, "value": [NOW, str(value)]}
        for name, value in series.items()
    ]
    hold = Hold.parse(json.dumps({"data": {"result": result}}))
    return Gates(hold, "", MasterCI("green", "ok", "", "", _green(runs)), "").prod()


@given(
    verdict=st.sampled_from(sorted(Verdict)),
    cause=st.sampled_from(["", *sorted(Cause)]),
    landing=_LANDING,
    lag=st.none() | _AGO,
    runs=st.lists(_RUN, max_size=3),
    soaked=st.none() | _AGO,
)
def test_a_promotion_clears_only_a_landing_whose_commit_it_deployed(
    status, verdict, cause, landing, lag, runs, soaked
):
    prod = Prod(
        None if lag is None else NOW - lag,
        _green(runs),
        None if soaked is None else NOW - soaked,
    )
    place = _place(status, verdict, cause, landing, prod)
    action = next_action(verdict, cause, 1)
    if action is Next.DONE or not place.finished:
        return
    merged_ago, ago = landing
    soaked_past = soaked is not None and soaked < merged_ago
    covered = lag is not None and ago > lag
    pushed_later = lag is not None and any(
        pushed < merged_ago and green > lag for pushed, green in runs
    )
    assert (
        (cause in SOAK_CAUSES and soaked_past)
        or (cause in PROMOTION_CAUSES and covered)
        or (action is Next.WAIT_LANDING_CLEAR and pushed_later)
    )


_TAGS = st.frozensets(st.sampled_from("abc"))


@given(tags=_TAGS, failed=_TAGS, later_tags=_TAGS, later_ago=_AGO)
# One of three tags failed, and the later landing gated that one alone.
@example(
    tags=frozenset("abc"),
    failed=frozenset("a"),
    later_tags=frozenset("a"),
    later_ago=0,
)
def test_an_unhealthy_landing_clears_only_once_each_failed_tag_settles(
    status, tags, failed, later_tags, later_ago
):
    """With no failed tag on record, any of the landing's tags may be the unhealthy one."""
    failed &= tags
    first = states.Ended(
        "71",
        "daniel-box",
        "verdict",
        Verdict.UNHEALTHY,
        NOW - 3600,
        "",
        tags,
        Next.FIX_AND_RERUN,
        NOW - 3700,
        failed=failed,
    )
    later = replace(
        first,
        pr="72",
        verdict=Verdict.SETTLED,
        since=NOW - later_ago,
        tags=later_tags,
        failed=frozenset(),
    )
    seen = replace(status, ended=(later, first))
    place = changes._ended_place(first, seen, changes.MERGED, Prod(None, (), None), {})
    settled = tags and (failed or tags) <= later_tags and later_ago < 3600
    assert place.needs_action is not bool(settled)


@given(read_ago=_AGO, lag=_AGO, landing=_LANDING, runs=st.lists(_RUN, max_size=3))
# Prod holds the older green run and not the newest one.
@example(read_ago=0, lag=100, landing=(400, 350), runs=[(60, 30), (300, 200)])
def test_a_commit_that_went_green_after_the_exporters_read_never_clears_a_ci_red_landing(
    status, read_ago, lag, landing, runs
):
    prod = _read_prod(
        runs,
        hold_active=0,
        unpromoted_age_seconds=lag,
        read_timestamp_seconds=NOW - read_ago,
    )
    place = _place(status, Verdict.CI_RED, "", landing, prod)
    held = [g > read_ago + lag for p, g in runs if p < landing[0]]
    assert place.needs_action is not any(held)


@given(
    held=st.booleans(),
    lag=_AGO,
    last_good_ago=st.none() | _AGO,
    landing=_LANDING,
    runs=st.lists(_RUN, max_size=3),
)
def test_a_failed_soak_clears_only_once_last_good_passes_its_merge_with_no_hold(
    status, held, lag, last_good_ago, landing, runs
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Rules for editing the daemon and the page
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    series = {
        "hold_active": int(held),
        "unpromoted_age_seconds": lag,
        "read_timestamp_seconds": NOW,
    }
    if last_good_ago is not None:
        series["last_good_pushed_timestamp_seconds"] = NOW - last_good_ago
    prod = _read_prod(runs, **series)
    place = _place(status, Verdict.DEPLOY_FAILED, Cause.SOAK_FAILED, landing, prod)
    soaked_past = last_good_ago is not None and last_good_ago < landing[0]
    assert place.needs_action is not (soaked_past and not held)

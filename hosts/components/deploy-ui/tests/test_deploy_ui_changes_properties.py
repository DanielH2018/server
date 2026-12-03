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
from deploy_ui_lib.deploy_ui_gates import Prod

NOW = 1_764_300_000.0
_AGO = st.integers(min_value=0, max_value=7200)


@pytest.fixture(scope="module")
def status(tmp_path_factory) -> states.Status:
    found = land_status.read(tmp_path_factory.mktemp("run_lock"), "daniel-box", NOW)
    return states.Status.parse(json.loads(json.dumps(asdict(found))))


def _place(
    status: states.Status, verdict: str, cause: str, ago: float, prod: Prod
) -> changes.Place:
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
    )
    return changes._ended_place(record, status, changes.MERGED, prod)


@given(
    verdict=st.sampled_from(sorted(Verdict)),
    cause=st.sampled_from(["", *sorted(Cause)]),
    ago=_AGO,
    lag=st.none() | _AGO,
    green_ago=st.lists(_AGO, max_size=3),
)
def test_a_promotion_clears_only_a_landing_whose_commit_it_deployed(
    status, verdict, cause, ago, lag, green_ago
):
    since = NOW - ago
    promoted_before = None if lag is None else NOW - lag
    greens = tuple(NOW - g for g in green_ago)
    place = _place(status, verdict, cause, ago, Prod(promoted_before, greens))
    action = next_action(verdict, cause, 1)
    if action is Next.DONE or not place.finished:
        return
    covered = promoted_before is not None and since < promoted_before
    green_after = promoted_before is not None and any(
        since < g < promoted_before for g in greens
    )
    assert (cause in PROMOTION_CAUSES and covered) or (
        action is Next.WAIT_LANDING_CLEAR and green_after
    )


@given(ago=_AGO, green_ago=st.lists(_AGO, max_size=3))
def test_a_ci_red_landing_clears_once_prod_holds_a_commit_green_after_it(
    status, ago, green_ago
):
    greens = tuple(NOW - g for g in green_ago)
    place = _place(status, Verdict.CI_RED, "", ago, Prod(NOW + 1, greens))
    assert place.needs_action is all(g >= ago for g in green_ago)

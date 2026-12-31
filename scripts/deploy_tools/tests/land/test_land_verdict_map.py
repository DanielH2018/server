"""The verdict map: which verdicts each state lists, and the check on a landing's end.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_verdict_map.py
"""

import pytest

from _land_fakes import Fakes
from deploy_tools.land_lib import handoff, pipeline
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.outcome import Verdict
from deploy_tools.land_lib.verdict_map import ENDS, UnlistedVerdict
from lib.exit_codes import LAND_GAVE_UP


def test_every_verdict_is_listed_by_some_state():
    listed = frozenset().union(*ENDS.values())
    assert [v for v in Verdict if v not in listed] == []


def test_every_state_has_a_row():
    assert set(ENDS) == set(State)


def test_a_landing_that_ends_with_a_verdict_its_state_lists_is_clean(landing):
    ln, _ = landing(Fakes(await_ci=[(1, "CI RED")]))
    assert pipeline.run(ln).verdict == Verdict.CI_RED
    assert ln.transitions.state is State.MASTER_CI


def test_a_landing_that_ends_with_a_verdict_its_state_does_not_list_is_flagged(landing):
    ln, _ = landing()

    def settles(*_):
        ln.finish(Verdict.SETTLED, 0, "settled by the master CI wait")

    ln.tools.await_ci = settles
    with pytest.raises(UnlistedVerdict, match="`settled` in state `master-ci`"):
        pipeline.run(ln)


def test_a_handoff_that_ends_with_a_verdict_handed_off_does_not_list_is_flagged():
    with pytest.raises(UnlistedVerdict, match="`merge-timeout` in state `handed-off`"):
        handoff._stopped("999", LAND_GAVE_UP, "the unit gave up", Verdict.MERGE_TIMEOUT)

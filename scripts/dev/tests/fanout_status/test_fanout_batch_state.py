"""Every batch state has its exit tier, and the string form `status --json` prints.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_batch_state.py
"""

import json

import pytest

from dev.fanout_lib.batch_state import BatchState
from dev.fanout_lib.status import BatchStatus, status_line
from lib.exit_codes import (
    FANOUT_PLACE_BATCH_FAILED,
    FANOUT_PLACE_FAILED,
    FANOUT_PLACE_OK,
    FANOUT_PLACE_UNREAD,
)

TIERS = {
    BatchState.RUNNING: FANOUT_PLACE_OK,
    BatchState.DONE: FANOUT_PLACE_OK,
    BatchState.LANDED: FANOUT_PLACE_OK,
    BatchState.CLEANED: FANOUT_PLACE_OK,
    BatchState.PARKED: FANOUT_PLACE_FAILED,
    BatchState.NEEDS_INPUT: FANOUT_PLACE_FAILED,
    BatchState.NO_PR: FANOUT_PLACE_FAILED,
    BatchState.NO_VERDICT: FANOUT_PLACE_FAILED,
    BatchState.NO_REPORT: FANOUT_PLACE_FAILED,
    BatchState.FAILED: FANOUT_PLACE_BATCH_FAILED,
    BatchState.UNREAD: FANOUT_PLACE_UNREAD,
}


@pytest.mark.parametrize("state", list(BatchState))
def test_every_state_has_its_exit_tier(state):
    s = BatchStatus("7", state, "", "", 0, "")
    _line, tier = status_line(s, "daniel-box", "b", lambda *_: "", str)
    assert tier == TIERS[state]


def test_a_state_prints_as_its_string():
    assert json.dumps({"state": BatchState.NEEDS_INPUT}) == '{"state": "needs-input"}'

"""A running batch stalled over its unit's MemoryHigh reads as needing a hand, not as `running`.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_status_throttled.py
"""

import pytest

from dev.fanout_lib.launch_gates import _stopped
from dev.fanout_lib.manifest import Batch
from dev.fanout_lib.status import parse_status, status_line

B = Batch("b", "daniel-box", "/w/b", "worktree-fanout-b", "fanout-b.service", [1], "t")
GIB = 1024**3


def _running(current: str, high: str, pressure: str | None) -> str:
    props = (
        f"=== b\nActiveState=active\nResult=success\nExecMainStatus=0\n"
        f"MemoryCurrent={current}\nMemoryHigh={high}\nMemoryMax={6 * GIB}\n"
    )
    if pressure is not None:
        props += f"MemoryPressureFull={pressure}\n"
    return props + "--- stderr\n--- report\n"


# 4.78 GiB against a 4 GiB MemoryHigh with every task stalled, as batch 11948 read.
STALLED = _running(str(int(4.78 * GIB)), str(4 * GIB), "97.31")


def test_a_unit_stalled_over_its_memory_high_is_flagged():
    # fact: .claude/skills/issue-fanout/SKILL.md#3. Spawn
    st = parse_status([B], STALLED)[0]
    line, tier = status_line(st, B.host, B.branch, lambda *_: "", str)
    assert st.state == "running" and st.throttled and tier == 1
    assert (
        f"systemctl --user set-property --runtime fanout-b.service MemoryHigh={6 * GIB}"
        in line
    )
    # The unit is alive, so it keeps its placement reservation.
    assert not _stopped(st)


@pytest.mark.parametrize(
    "block",
    [
        # Over MemoryHigh while reclaim keeps up: healthy batches do this every week.
        _running(str(int(4.2 * GIB)), str(4 * GIB), "0.40"),
        # Stalled, but under MemoryHigh: the pressure comes from somewhere else.
        _running(str(3 * GIB), str(4 * GIB), "97.31"),
        _running(str(5 * GIB), "infinity", "97.31"),
        # No cgroup to read pressure from.
        _running(str(5 * GIB), str(4 * GIB), None),
        _running("[not set]", str(4 * GIB), "97.31"),
    ],
)
def test_a_unit_not_stalled_over_its_memory_high_is_clean(block):
    st = parse_status([B], block)[0]
    _, tier = status_line(st, B.host, B.branch, lambda *_: "", str)
    assert st.state == "running" and not st.throttled and tier == 0

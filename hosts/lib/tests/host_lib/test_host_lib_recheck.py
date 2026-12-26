"""The second reading a Python check or job takes before it reports.

Run: uv run pytest hosts/lib/tests/host_lib/test_host_lib_recheck.py
"""

import pytest

import host_lib


@pytest.mark.parametrize(
    ("readings", "stands", "waits"),
    [
        pytest.param(["up", "down"], "up", 0, id="good"),
        pytest.param(["down", "up"], "up", 1, id="one-bad-reading"),
        pytest.param(["down", "still down"], "still down", 1, id="lasting-fault"),
    ],
)
def test_recheck_if_down_reads_again_only_after_a_down(readings, stands, waits):
    left, slept = iter(readings), []
    assert (
        host_lib.recheck_if_down(lambda: next(left), "up".__eq__, slept.append)
        == stands
    )
    assert len(slept) == waits


class _Job:
    """Fails for each reason in `reasons` in turn, and exits 1 on a new reason only."""

    def __init__(self, disk: dict, reasons: list[str | None]):
        self.state = disk
        self._reasons = reasons

    def main(self) -> int:
        reason, before = self._reasons.pop(0), self.state.pop("failure", None)
        if reason is None:
            return 0
        self.state["failure"] = {"reason": reason}
        return int(self.state["failure"] != before)


@pytest.mark.parametrize(
    ("reasons", "code", "runs"),
    [
        pytest.param([None, "io"], 0, 1, id="good"),
        pytest.param(["io", None], 0, 2, id="one-bad-run"),
        pytest.param(["io", "io"], 1, 2, id="lasting-fault"),
        pytest.param(["io", "key"], 1, 2, id="fails-again-for-another-reason"),
        pytest.param(["refused", None], 1, 1, id="an-event-a-second-run-clears"),
    ],
)
def test_exit_confirmed_exits_1_when_the_second_run_fails_too(reasons, code, runs):
    disk, left = {}, list(reasons)
    assert (
        host_lib.exit_confirmed(lambda: _Job(disk, left), ("refused",), lambda _: None)
        == code
    )
    assert len(reasons) - len(left) == runs


def test_a_failure_already_paged_stays_quiet_and_runs_once():
    disk = {"failure": {"reason": "io"}}
    left: list[str | None] = ["io", "io"]
    assert host_lib.exit_confirmed(lambda: _Job(disk, left), sleep=lambda _: None) == 0
    assert left == ["io"]

"""The poller counts the newest triage runs in a row that ended without a diagnosis."""

import json
import os

import claude_triage_poll as poll
import claude_triage_run as run
import pytest
from _triage_poll_world import T0, poll_once, reads, write_config

FOUND = {"structured_output": {"confidence": "high"}}
UNSURE = {"structured_output": {"confidence": "low"}}
LIMIT = {"is_error": True, "result": "You've hit your weekly limit"}


def _record(runs_dir, name: str, state: str, minute: int) -> None:
    path = runs_dir / f"{name}.json"
    path.write_text(json.dumps({"episode_id": name, "state": state}))
    os.utime(path, (T0 + 60 * minute, T0 + 60 * minute))


@pytest.mark.parametrize(
    "results, count",
    [
        ([], 0),
        ([LIMIT, LIMIT, FOUND], 0),
        ([FOUND, LIMIT, UNSURE, LIMIT], 3),
        ([LIMIT, UNSURE], 2),
    ],
    ids=["no runs", "newest found a cause", "three since a cause", "never one"],
)
def test_the_count_is_the_newest_runs_in_a_row_without_a_diagnosis(
    tmp_path, results, count
) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    # Names sort against time, so an order taken from the names would fail.
    for minute, result in enumerate(results):
        _record(tmp_path, f"{9 - minute}", run.classify(result, False), minute)
    assert poll.undiagnosed_runs(tmp_path) == count


@pytest.mark.parametrize("runs", [0, 3])
def test_each_poll_writes_the_count_with_or_without_a_runs_directory(
    tmp_path, runs
) -> None:
    config = write_config(tmp_path, "shadow")
    state = tmp_path / "state"
    for minute in range(runs):
        (state / "runs").mkdir(exist_ok=True)
        _record(state / "runs", f"{minute}", "capped", minute)
    assert poll_once(config, reads([]), []) == 0
    written = (state / poll.UNDIAGNOSED_FILE).read_text().splitlines()
    assert written[-1] == f"{poll.UNDIAGNOSED_METRIC} {runs}"

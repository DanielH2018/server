"""The `fanout` source cc-wait reads, driven with the rows `fanout.py place status --json` prints.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_probe.py
"""

import json

import pytest

from dev.fanout_lib import headroom_probe, place, wait_probe
from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.batch_state import BatchState
from _fanout_fakes import fake_tools, ok


def status(**runs: tuple[int, list[dict]]):
    """A status reader answering each run id with (exit tier, rows)."""
    return lambda run_id: runs[run_id]


def row(
    batch: str,
    state: str,
    line: str = "",
    throttled: bool = False,
) -> dict:
    """One row as `status --json` prints it; `host`, `branch` and `pr_url` are not read."""
    return {
        "batch": batch,
        "host": "daniel-box",
        "branch": f"worktree-fanout-{batch}",
        "state": state,
        "pr_url": "",
        "line": line or f"{batch} on daniel-box: {state}",
        "throttled": throttled,
    }


@pytest.mark.parametrize(
    ("others", "detail"),
    [
        pytest.param(
            [row("b", "needs-input"), row("c", "landed")],
            "1 running; 2 finished (b needs-input)",
            id="finished",
        ),
        pytest.param(
            [row("b", "running", throttled=True)],
            "1 running; 0 finished; 1 throttled (b throttled)",
            id="throttled",
        ),
    ],
)
def test_a_batch_needing_a_hand_is_named_while_others_run(others, detail):
    reading = wait_probe.read(["r1"], status(r1=(1, [row("a", "running"), *others])))
    assert json.loads(reading.to_json()) == {"state": "running", "detail": detail}


def test_every_batch_done_is_finished_and_counts_them():
    rows = [row("a", "done"), row("b", "landed")]
    reading = wait_probe.read(["r1"], status(r1=(0, rows)))
    assert json.loads(reading.to_json()) == {
        "state": "finished",
        "detail": "2 batches finished",
    }


def test_output_with_no_batch_row_is_unreadable_not_finished():
    """An empty read's worst tier is 0, which read `finished` before this was refused."""
    with pytest.raises(wait_probe.Unreadable):
        wait_probe.read(["r1"], status(r1=(0, [])))


def test_a_batch_needing_a_hand_ends_needs_attention_with_its_line():
    line = "b on daniel-box: needs-input needs input: which host?"
    rows = [row("a", "landed"), row("b", "needs-input", line)]
    reading = wait_probe.read(["r1"], status(r1=(1, rows)))
    assert json.loads(reading.to_json()) == {"state": "needs-attention", "detail": line}


def test_a_throttled_batch_ends_the_wait_needing_attention():
    line = "b on daniel-box: running (throttled: ...)"
    rows = [row("a", "landed"), row("b", "running", line, throttled=True)]
    reading = wait_probe.read(["r1"], status(r1=(1, rows)))
    assert json.loads(reading.to_json()) == {"state": "needs-attention", "detail": line}


def test_a_failed_batch_ends_failed():
    rows = [row("a", "failed")]
    assert wait_probe.read(["r1"], status(r1=(5, rows))).state == "failed"


def test_a_host_whose_status_read_timed_out_keeps_the_wait_open():
    rows = [row("a", BatchState.UNREAD), row("b", "landed")]
    assert wait_probe.read(["r1"], status(r1=(1, rows))).state == "running"


def test_several_runs_are_one_wait():
    readers = status(r1=(0, [row("a", "landed")]), r2=(0, [row("b", "running")]))
    assert wait_probe.read(["r1", "r2"], readers).state == "running"


def test_a_run_whose_last_batch_was_cleaned_reads_finished(tmp_path):
    """The real `clean` and `status --json`, so the probe and `status` cannot drift."""
    run_id = "20261017T004858Z"
    b = Batch("1", "daniel-box", "/w1", "worktree-fanout-1", "fanout-1", [1], "t")
    save(Manifest(run_id, "o", [b]), root=tmp_path)
    tools, _run = fake_tools(answers={"daniel-box": ok("removed: /w1")})

    def main(argv):
        return place.main([*argv, "--manifest-root", str(tmp_path)], tools)

    assert main(["clean", run_id]) == 0
    rc, rows = wait_probe.read_status(run_id, main)
    assert [(r["batch"], r["state"]) for r in rows] == [("1", "cleaned")]
    reading = wait_probe.read([run_id], status(**{run_id: (rc, rows)}))
    assert json.loads(reading.to_json()) == {
        "state": "finished",
        "detail": "1 batches finished",
    }


@pytest.mark.parametrize(
    ("terminal", "still_open"),
    [
        pytest.param(wait_probe.TERMINAL, wait_probe.State.RUNNING, id="fanout"),
        pytest.param(
            headroom_probe.TERMINAL, headroom_probe.State.FULL, id="fanout-headroom"
        ),
    ],
)
def test_the_declared_states_keep_cc_wait_s_contract(terminal, still_open):
    codes = set(terminal.values())
    assert not {2, 75} & codes
    assert any(code != 0 for code in codes)
    assert still_open not in terminal


def test_an_unknown_run_is_refused():
    assert wait_probe.main(["--describe", "no-such-run-20000101T000000Z"]) == 1

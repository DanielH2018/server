"""The `fanout` source cc-wait reads, driven with the rows `fanout.py place status --json` prints.

Run: uv run pytest scripts/dev/tests/test_wait_probe.py
"""

import json

import pytest

from dev.fanout_lib import place
from dev.fanout_lib import wait_probe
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
    awaiting: bool = False,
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
        "awaiting_lander": awaiting,
        "throttled": throttled,
    }


def test_a_running_batch_keeps_the_wait_open_and_counts_the_finished_ones():
    rows = [row("a", "running"), row("b", "done"), row("c", "landed")]
    reading = wait_probe.read(["r1"], status(r1=(0, rows)))
    assert json.loads(reading.to_json()) == {
        "state": "running",
        "detail": "1 running; 2 finished",
    }


def test_a_finished_batch_needing_a_hand_is_named_while_others_run():
    rows = [row("a", "running"), row("b", "needs-input"), row("c", "landed")]
    reading = wait_probe.read(["r1"], status(r1=(1, rows)))
    assert json.loads(reading.to_json()) == {
        "state": "running",
        "detail": "1 running; 2 finished (b needs-input)",
    }


def test_every_batch_done_is_finished_and_counts_them():
    rows = [row("a", "done"), row("b", "landed")]
    reading = wait_probe.read(["r1"], status(r1=(0, rows)))
    assert json.loads(reading.to_json()) == {
        "state": "finished",
        "detail": "2 batches finished",
    }


def test_a_done_batch_awaiting_the_server_lander_keeps_the_wait_open():
    rows = [row("a", "done", awaiting=True), row("b", "landed")]
    reading = wait_probe.read(["r1"], status(r1=(0, rows)))
    assert json.loads(reading.to_json()) == {
        "state": "running",
        "detail": "0 running; 1 finished; 1 awaiting the server lander",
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


def test_a_throttled_batch_is_named_while_others_run():
    rows = [row("a", "running"), row("b", "running", throttled=True)]
    reading = wait_probe.read(["r1"], status(r1=(1, rows)))
    assert json.loads(reading.to_json()) == {
        "state": "running",
        "detail": "1 running; 0 finished; 1 throttled (b throttled)",
    }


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


def test_read_status_reads_the_json_rows_status_prints(tmp_path):
    """The real `status --json` path end to end, so the probe and `status` cannot drift."""
    cleaned = Batch("1", "daniel-box", "/w1", "b1", "u1", [1], "t", "2026-10-09T00:00Z")
    save(Manifest("20260101T000010Z", "o", [cleaned]), root=tmp_path)
    tools, _run = fake_tools()

    def main(argv):
        return place.main([*argv, "--manifest-root", str(tmp_path)], tools)

    rc, rows = wait_probe.read_status("20260101T000010Z", main)
    assert rc == 0
    assert [(r["batch"], r["state"]) for r in rows] == [("1", "cleaned")]


def _clean_every_batch(root, run_id):
    """A one-batch manifest for `run_id`, then a real `clean` that removes the batch."""
    b = Batch("1", "daniel-box", "/w1", "worktree-fanout-1", "fanout-1", [1], "t")
    save(Manifest(run_id, "o", [b]), root=root)
    tools, _run = fake_tools(answers={"daniel-box": ok("removed: /w1")})
    assert place.main(["clean", run_id, "--manifest-root", str(root)], tools) == 0


def _status_under(root):
    """`read_status` through the real `place.main`, pointed at `root`."""
    tools, _run = fake_tools()

    def main(argv):
        return place.main([*argv, "--manifest-root", str(root)], tools)

    return lambda run_id: wait_probe.read_status(run_id, main)


def test_a_run_whose_last_batch_was_cleaned_reads_finished(tmp_path):
    """`clean` retires the manifest rather than deleting it, so the read is no error (#4907)."""
    _clean_every_batch(tmp_path, "20261017T004858Z")
    state = wait_probe.read(["20261017T004858Z"], _status_under(tmp_path))
    assert json.loads(state.to_json()) == {
        "state": "finished",
        "detail": "1 batches finished",
    }


def test_a_cleaned_run_keeps_the_watch_on_a_live_one(tmp_path):
    """The issue's verify-by: the second run is still reported after the first is cleaned."""
    _clean_every_batch(tmp_path, "20261017T004858Z")
    real = _status_under(tmp_path)

    def readers(run_id):
        return (
            real(run_id) if run_id == "20261017T004858Z" else (0, [row("b", "running")])
        )

    state = wait_probe.read(["20261017T004858Z", "20261017T010000Z"], readers)
    assert state.state == "running"


def test_a_run_id_that_never_existed_is_unreadable_not_finished(tmp_path):
    """A typo must not read as a finished run, retired runs or not."""
    _clean_every_batch(tmp_path, "20261017T004858Z")
    with pytest.raises(wait_probe.Unreadable):
        wait_probe.read(["20261017T004859Z"], _status_under(tmp_path))


def test_the_declared_states_keep_cc_wait_s_contract():
    codes = set(wait_probe.TERMINAL.values())
    assert not {2, 75} & codes
    assert any(code != 0 for code in codes)


def test_an_unknown_run_is_refused():
    assert wait_probe.main(["--describe", "no-such-run-20000101T000000Z"]) == 1

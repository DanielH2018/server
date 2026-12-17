"""`fanout.py board`: each standing batch read from its host alone, for the deploy UI.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_batch_board.py
"""

import json
import subprocess

from dev.fanout_lib.batch_board import main
from dev.fanout_lib.manifest import Batch, Manifest, save
from _fanout_fakes import fake_tools, ok


def test_board_reads_each_batch_from_its_host_and_blanks_a_host_that_times_out(
    tmp_path, capsys
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    box = Batch("1", "daniel-box", "/w1", "worktree-fanout-1", "u1", [1], "t")
    server = Batch("2", "daniel-server", "/w2", "worktree-fanout-2", "u2", [2], "t")
    save(Manifest("20260101T000010Z", "worktree-a", [box, server]), root=tmp_path)
    tools, run = fake_tools()
    run.answers_by_call = [
        ok(
            "--- board 1\nphase review\nphase_since 1700000000\n"
            "=== 1\nActiveState=active\nResult=success\nExecMainStatus=0\n--- stderr\n--- report\n"
        ),
        subprocess.TimeoutExpired("ssh", 30),
    ]
    assert main(["--manifest-root", str(tmp_path)], tools) == 0
    rows = {r["batch"]: r for r in json.loads(capsys.readouterr().out)}
    read = ("state", "running", "phase", "phase_since")
    assert {k: rows["1"][k] for k in read} == {
        "state": "running",
        "running": True,
        "phase": "review",
        "phase_since": 1700000000.0,
    }
    assert (rows["2"]["state"], rows["2"]["running"]) == ("unread", None)


def _board_row(tmp_path, capsys, props: str) -> dict:
    b = Batch("1", "daniel-box", "/w1", "worktree-fanout-1", "u1", [1], "t")
    save(Manifest("20260101T000010Z", "worktree-a", [b]), root=tmp_path)
    tools, run = fake_tools()
    run.answers = {
        "daniel-box": ok(
            "--- board 1\nphase review\nphase_since 1700000000\n"
            "=== 1\nActiveState=active\nResult=success\nExecMainStatus=0\n"
            f"{props}--- stderr\n--- report\n"
        )
    }
    assert main(["--manifest-root", str(tmp_path)], tools) == 0
    (row,) = json.loads(capsys.readouterr().out)
    return row


def test_board_names_a_batch_stalled_over_its_memory_high_is_flagged(tmp_path, capsys):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    gib = 1024**3
    row = _board_row(
        tmp_path,
        capsys,
        f"MemoryCurrent={int(4.78 * gib)}\nMemoryHigh={4 * gib}\n"
        f"MemoryMax={6 * gib}\nMemoryPressureFull=97.31\n",
    )
    assert row["running"] is True
    assert row["throttled"].startswith(
        "throttled: 4.78 GiB over its MemoryHigh of 4.00 GiB, full memory pressure 97%"
    )


def test_board_leaves_a_batch_over_its_memory_high_that_reclaims_unthrottled_is_clean(
    tmp_path, capsys
):
    gib = 1024**3
    row = _board_row(
        tmp_path,
        capsys,
        f"MemoryCurrent={int(4.2 * gib)}\nMemoryHigh={4 * gib}\nMemoryPressureFull=0.40\n",
    )
    assert (row["running"], row["throttled"]) == (True, "")

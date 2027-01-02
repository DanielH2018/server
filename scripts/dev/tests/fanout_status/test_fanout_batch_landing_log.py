"""The dispatcher's readers find a batch's landing log in its own directory, past its worktree.

`detach.batch_log_dir` is where `land.sh --detach` writes for a fan-out batch. Each test runs the
shell command a reader or the launch sends to the batch's host, with a `systemctl` stub, and
reads what it prints or leaves.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_batch_landing_log.py
"""

import json
import os
import stat

from deploy_tools.land_lib.detach import (
    LOG_ROOT_ENV,
    batch_log_dir,
    fresh_batch_log_dir_command,
)
from dev.fanout_lib.brief import LANDS
from dev.fanout_lib.launch import create_worktree_command
from dev.fanout_lib.target import worktree_path
from dev.fanout_lib.manifest import Batch
from dev.fanout_lib.resume import read_command
from dev.fanout_lib.status import status_command, parse_status
from lib.git_testing import scrubbed_env
from lib.proc_testing import fake_bin, run

PR_URL = "https://github.com/DanielH2018/server/pull/1500"
LOG = "land1500-20261204-100000.log"
SYSTEMCTL = (
    "#!/bin/sh\nprintf 'ActiveState=inactive\\nResult=success\\nExecMainStatus=0\\n'\n"
)


def _batch(tmp_path, name="b"):
    worktree = tmp_path / f"fanout-{name}"
    (worktree / ".fanout").mkdir(parents=True)
    report = {"type": "result", "result": f"Opened {PR_URL} for #1."}
    (worktree / ".fanout" / "report.json").write_text(json.dumps(report) + "\n")
    unit = f"fanout-{name}"
    return Batch(name, LANDS, str(worktree), f"worktree-{unit}", unit, [1], "t")


def _plant(batch, text):
    logs = batch_log_dir(batch.worktree)
    logs.mkdir(parents=True)
    (logs / LOG).write_text(text)


def _on_the_host(tmp_path, command):
    stubs = fake_bin(tmp_path / "bin", systemctl=SYSTEMCTL)
    return run(["bash", "-c", command], env=scrubbed_env(), stub_bin=stubs).stdout


def test_status_reads_each_batchs_verdict_past_one_with_no_landing_log(tmp_path):
    batches = [_batch(tmp_path, "a"), _batch(tmp_path)]
    _plant(batches[1], "deploying\nVERDICT: settled (deployed)\n")
    out = _on_the_host(tmp_path, status_command(batches))
    assert [s.state for s in parse_status(batches, out)] == ["no-verdict", "done"]


def test_status_does_not_read_a_log_directory_that_is_a_symlink(tmp_path):
    batch = _batch(tmp_path)
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / LOG).write_text("VERDICT: settled (deployed)\n")
    logs = batch_log_dir(batch.worktree)
    logs.parent.mkdir(parents=True, exist_ok=True)
    logs.symlink_to(planted)
    out = _on_the_host(tmp_path, status_command([batch]))
    assert parse_status([batch], out)[0].state == "no-verdict"


def test_resume_reads_the_batchs_own_log_from_its_log_directory(tmp_path):
    batch = _batch(tmp_path)
    _plant(batch, "LAND-RESULT: verdict=pr-ci-red\nVERDICT: pr-ci-red (red)\n")
    stdout = _on_the_host(tmp_path, read_command(batch))
    landing = stdout.split("--- landing\n")[1].split("--- conflicts")[0]
    assert landing.startswith(str(batch_log_dir(batch.worktree) / LOG))
    assert "VERDICT: pr-ci-red" in landing


def test_a_launch_moves_an_earlier_batchs_logs_aside_and_starts_an_empty_private_directory(
    tmp_path,
):
    worktree = tmp_path / "server" / ".claude" / "worktrees" / "fanout-7"
    logs = batch_log_dir(worktree)
    logs.mkdir(parents=True)
    (logs / LOG).write_text(
        "merged after 41s, 12s of it waiting for the landing turn\n"
    )

    run(["bash", "-c", fresh_batch_log_dir_command(worktree)], check=True)

    (moved,) = [p for p in logs.parent.iterdir() if p.name.startswith(f"{logs.name}.")]
    assert "merged after 41s" in (moved / LOG).read_text()
    assert list(logs.iterdir()) == []
    assert stat.S_IMODE(os.lstat(logs).st_mode) == 0o700


def test_a_launch_refuses_a_per_user_log_directory_that_is_a_symlink(
    tmp_path, monkeypatch
):
    (tmp_path / "planted").mkdir()
    (tmp_path / "landings").symlink_to(tmp_path / "planted")
    monkeypatch.setenv(LOG_ROOT_ENV, str(tmp_path / "landings"))
    done = run(["bash", "-c", fresh_batch_log_dir_command(worktree_path("b"))])
    assert done.returncode != 0
    assert list((tmp_path / "planted").iterdir()) == []


def test_the_launch_makes_the_log_directory_before_it_creates_the_worktree():
    command = create_worktree_command("b")
    reset = fresh_batch_log_dir_command(worktree_path("b"))
    assert (
        command.index("test ! -e")
        < command.index(reset)
        < command.index("worktree add")
    )

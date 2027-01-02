"""Worktree and launch commands, and the manifest — spec §3-4.

The brief `render_brief` writes is `test_fanout_brief.py`.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_launch.py
"""

import dataclasses
import json
import shlex
import subprocess
from datetime import UTC, datetime

import pytest

from dev.fanout_lib.account import AGENT, OWN, PROFILE_ENV
from dev.fanout_lib.launch import (
    REVIEW_RUNTIME_MAX_S,
    LaunchError,
    create_worktree_command,
    launch,
    launch_command,
    remove_worktree_command,
    systemd_run_command,
    unit_name,
    unit_path,
    venv_sync_command,
)
from dev.fanout_lib.target import worktree_path
from dev.fanout_lib.manifest import (
    Batch,
    Manifest,
    load,
    new_run_id,
    save,
    unused_run_id,
)
from dev.fanout_lib.target import server_target
from _fanout_fakes import as_operator, fake_tools, ok
from _review_fakes import _pipeline

from lib.proc_testing import fake_bin

from lib.repo_paths import REPO as REPO_ROOT


def test_argv_picks_ssh_for_a_remote_host_and_bash_for_the_local_one():
    # Assert on the argv builder: leakguard fails the test if `ssh` is invoked, stubbed or not.
    from dev.fanout_lib.transport import CONNECT_TIMEOUT_S, _argv
    from lib.ssh import ssh_command

    assert _argv("daniel-server", "echo hi", "daniel-box") == [
        *ssh_command(CONNECT_TIMEOUT_S),
        "daniel-server",
        "echo hi",
    ]
    assert _argv("daniel-box", "echo hi", "daniel-box") == ["bash", "-c", "echo hi"]


def test_run_command_hands_the_pinned_bus_to_the_local_child(monkeypatch):
    """The builder above is what the local leg actually runs under: a child started from a
    shell with both stripped still sees both. `bash -c echo` stays inside the process tree,
    so leakguard has nothing to object to."""
    import os

    from dev.fanout_lib.transport import run_command

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    proc = run_command(
        "here",
        'echo "$XDG_RUNTIME_DIR $DBUS_SESSION_BUS_ADDRESS"',
        10.0,
        local_host="here",
    )
    uid = os.getuid()
    assert proc.stdout.strip() == f"/run/user/{uid} unix:path=/run/user/{uid}/bus"


def test_the_existence_check_is_the_first_step_of_the_launch_command():
    """Before `fetch`, so a relaunch never reaches the `worktree add` whose cleanup deletes."""
    cmd = as_operator(launch_command("b"))
    assert cmd.index("fanout-step: exists") < cmd.index(
        "git -C /home/ubuntu/server fetch --no-auto-maintenance origin"
    )
    assert cmd.startswith(f"test ! -e {as_operator(worktree_path('b'))} && ")
    assert "! git -C /home/ubuntu/server show-ref --verify --quiet " in cmd
    assert "refs/heads/worktree-fanout-b" in cmd


def test_an_existing_worktree_or_branch_is_refused_without_removing_anything():
    tools, run = fake_tools(
        {
            "daniel-server": subprocess.CompletedProcess(
                [], 1, stdout="", stderr="fanout-step: exists\n"
            )
        }
    )
    with pytest.raises(LaunchError) as excinfo:
        launch(tools, "daniel-server", "b", "BRIEF", issues=[1])
    message = str(excinfo.value)
    assert "worktree-fanout-b" in message and "clean <run-id>" in message
    assert len(run.calls) == 1
    assert not any("worktree remove" in c[1] for c in run.calls)


def test_the_worktree_command_fetches_before_adding_from_origin_master():
    cmd = as_operator(create_worktree_command("b"))
    assert cmd.index(
        "git -C /home/ubuntu/server fetch --no-auto-maintenance origin"
    ) < cmd.index("worktree add")
    assert "-b worktree-fanout-b" in cmd and "origin/master" in cmd
    # The lock follows the add so a merged-worktree prune never sees the tree unlocked.
    assert cmd.index("worktree add") < cmd.index("worktree lock")
    assert f"worktree lock --reason fanout-b {as_operator(worktree_path('b'))}" in cmd
    assert cmd.rstrip().endswith('fanout-step: worktree lock" >&2; exit 1; }')


def test_the_systemd_run_command_is_a_transient_user_service_reading_the_brief():
    cmd = as_operator(systemd_run_command("b"))
    assert " systemd-run --user --unit fanout-b " in cmd
    assert "--scope" not in cmd  # a scope would tie the agent to the launching ssh
    assert "-p WorkingDirectory=/home/ubuntu/server/.claude/worktrees/fanout-b" in cmd
    assert (
        "StandardInput=file:/home/ubuntu/server/.claude/worktrees/fanout-b/.fanout/brief.md"
        in cmd
    )
    assert (
        "StandardOutput=file:/home/ubuntu/server/.claude/worktrees/fanout-b/.fanout/report.json"
        in cmd
    )
    # The worktree's script: the primary checkout can lag origin/master and predate it.
    assert " scripts/dev/fanout.py review --batch b --repo DanielH2018/server" in cmd
    assert f"-p RuntimeMaxSec={REVIEW_RUNTIME_MAX_S} " in cmd
    assert (REPO_ROOT / "scripts/dev/fanout.py").is_file()


def test_an_agent_unit_runs_under_the_agent_users_home_path_and_profile_exports():
    """The agent user cannot read /home/ubuntu, and a unit reads no login profile.

    systemd-run also resolves `claude`/`uv` in its caller's PATH, not the unit's, and a
    non-interactive ssh as the agent user has no ~/.local/bin.
    """
    assert {name for name, _ in AGENT.environment} == set(PROFILE_ENV)
    cmd = systemd_run_command("b", server_target(AGENT))
    assert f"env PATH={unit_path('/var/lib/claude')} systemd-run " in cmd
    assert "-p Environment=PATH=/var/lib/claude/.local/bin:" in cmd
    for name, value in (("HOME", "/var/lib/claude"), *AGENT.environment):
        assert f"-p Environment={name}={value} " in cmd
    assert "/home/ubuntu/.local" not in cmd


@pytest.mark.parametrize("resume", [False, True], ids=["launch", "resume"])
def test_only_an_agent_users_batch_starts_without_saved_notes(resume):
    switch = "-p Environment=CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 "
    assert switch in systemd_run_command("b", server_target(AGENT), resume=resume)
    assert switch not in as_operator(systemd_run_command("b", resume=resume))


def test_the_implementer_phase_carries_the_headless_system_prompt(tmp_path):
    pipeline, _ = _pipeline(tmp_path, [])
    argv = pipeline._implementer()
    assert "needs input:" in argv[argv.index("--append-system-prompt") + 1]


@pytest.mark.parametrize("uv_exit", [0, 1], ids=["synced", "failed"])
def test_the_venv_sync_aims_at_the_batch_tree_and_a_failed_one_only_warns(
    tmp_path, uv_exit
):
    """Run as the launch chain runs it, before the `cat` that reads the brief from stdin."""
    fake_bin(
        tmp_path / ".local/bin",
        uv=f'cat >/dev/null\necho "$@" > {tmp_path}/argv\nexit {uv_exit}\n',
    )
    account = dataclasses.replace(OWN, home=str(tmp_path))
    cmd = venv_sync_command("b", server_target(account)) + " && cat"
    proc = subprocess.run(
        ["bash", "-c", cmd], input="BRIEF", capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0 and proc.stdout == "BRIEF"
    argv = (tmp_path / "argv").read_text().split()
    assert argv == ["--directory", worktree_path("b"), "sync", "--frozen", "--quiet"]
    assert ("uv sync in " in proc.stderr) == bool(uv_exit)
    assert "fanout-step:" not in proc.stderr


def test_launch_writes_the_brief_over_stdin_then_starts_the_unit():
    tools, run = fake_tools({"daniel-server": ok("")})
    batch = launch(tools, "daniel-server", "b", "BRIEF", issues=[1])
    # One ssh call per batch: add+lock, brief write and systemd-run folded into it.
    assert len(run.calls) == 1
    host, cmd, stdin = run.calls[0]
    assert host == "daniel-server" and stdin == "BRIEF"
    assert shlex.split(cmd)[:6] == ["timeout", "-k", "5", "120", "bash", "-c"]
    steps = ("worktree add", " sync --frozen", "cat > ", "systemd-run")
    assert [cmd.index(s) for s in steps] == sorted(cmd.index(s) for s in steps)
    assert batch.unit == "fanout-b" and batch.host == "daniel-server"


@pytest.mark.parametrize(
    ("step", "code", "stderr", "tree_removed"),
    [
        ("worktree add", 1, "fatal: branch exists", True),
        ("worktree lock", 1, "fatal: already locked", True),
        # No unit started and no manifest will name the batch, so the tree goes.
        ("systemd-run", 1, "Unit fanout-b.service already exists.", True),
        ("fetch", 1, "fatal: unable to access origin", False),
        ("brief write", 1, "brief.md: Permission denied", False),
        ("", 255, "ssh: connect to host daniel-server: Connection refused", False),
    ],
    ids=["add", "lock", "unit-start", "fetch", "brief-write", "ssh-refused"],
)
def test_a_failed_step_is_named_and_removes_only_a_tree_it_may_have_half_made(
    step, code, stderr, tree_removed
):
    tools, run = fake_tools({"daniel-server": ok("")})
    sentinel = f"\nfanout-step: {step}\n" if step else ""
    run.answers_by_call = [
        subprocess.CompletedProcess([], code, stdout="", stderr=stderr + sentinel)
    ]
    with pytest.raises(LaunchError) as excinfo:
        launch(tools, "daniel-server", "b", "BRIEF", issues=[1])
    said = f"{step or 'launch command'} failed ({code}): {stderr}"
    assert str(excinfo.value).startswith(said)
    cleanup = [remove_worktree_command("b")] if tree_removed else []
    assert [shlex.split(command)[-1] for _, command, _ in run.calls[1:]] == cleanup


def test_a_failed_cleanup_is_folded_into_the_launch_error():
    tools, run = fake_tools()
    run.answers_by_call = [
        subprocess.CompletedProcess(
            [], 1, stdout="", stderr="fatal: branch exists\nfanout-step: worktree add\n"
        ),
        subprocess.CompletedProcess(
            [], 128, stdout="", stderr="fatal: not a working tree"
        ),
    ]
    with pytest.raises(LaunchError) as excinfo:
        launch(tools, "daniel-server", "b", "BRIEF", issues=[1])
    assert "branch exists" in str(excinfo.value)
    assert "not a working tree" in str(excinfo.value)


def test_a_launch_timeout_still_cleans_up_and_raises():
    tools, run = fake_tools({"daniel-server": ok("")})
    run.answers_by_call = [subprocess.TimeoutExpired(cmd="git", timeout=120.0)]
    with pytest.raises(LaunchError, match="timed out"):
        launch(tools, "daniel-server", "b", "BRIEF", issues=[1])
    _, stop, cleanup = run.calls
    assert stop[1] == f"systemctl --user stop {unit_name('b')}"
    assert "worktree remove --force" in cleanup[1]


def test_a_launch_the_host_ended_for_time_stops_its_unit_then_cleans_up():
    tools, run = fake_tools({"daniel-server": ok("")})
    run.answers_by_call = [subprocess.CompletedProcess([], 124, stdout="", stderr="")]
    with pytest.raises(LaunchError, match="launch timed out"):
        launch(tools, "daniel-server", "b", "BRIEF", issues=[1])
    _, stop, cleanup = run.calls
    assert stop[1] == f"systemctl --user stop {unit_name('b')}"
    assert "worktree remove --force" in cleanup[1]


def test_a_unit_a_timed_out_launch_could_not_stop_is_named():
    tools, run = fake_tools({"daniel-server": ok("")})
    silent = subprocess.TimeoutExpired(cmd="ssh", timeout=1)
    run.answers_by_call = [silent, silent]
    with pytest.raises(LaunchError, match=f"{unit_name('b')} may be running there"):
        launch(tools, "daniel-server", "b", "BRIEF", issues=[1])


def test_manifest_round_trips_outside_the_repo(tmp_path):
    now = datetime(2026, 9, 9, 20, 30, tzinfo=UTC)
    m = Manifest(
        new_run_id(now),
        "worktree-orch",
        [
            Batch(
                "b",
                "daniel-box",
                worktree_path("b"),
                "worktree-fanout-b",
                "fanout-b",
                [1],
                now.isoformat(),
            )
        ],
    )
    path = save(m, root=tmp_path)
    assert path == tmp_path / "20260909T203000Z.json"
    assert load("20260909T203000Z", root=tmp_path) == m
    assert json.loads(path.read_text())["batches"][0]["host"] == "daniel-box"


def _one_batch_manifest(run_id="20260101T000000Z"):
    return Manifest(run_id, "o", [Batch("b", "h", "/w", "br", "u", [1], "t")])


def test_a_run_named_in_a_second_another_run_took_gets_the_next_free_id(tmp_path):
    save(_one_batch_manifest("20260101T000000Z"), root=tmp_path)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert unused_run_id(now, tmp_path) == "20260101T000001Z"


def test_a_save_that_fails_mid_write_leaves_the_previous_manifest_intact(tmp_path):
    """`clean` saves after every removal, so a crash mid-write is not a rare edge.

    An in-place write would truncate the file: `remote_fanout_lines` then skips the run in
    the SessionStart banner without a word, and `cmd_clean` cannot load it at all, leaving
    the worktrees it named locked on another host with nothing pointing at them.
    """

    first = _one_batch_manifest()
    manifest_file = save(first, root=tmp_path)
    before = manifest_file.read_text()

    def boom(_src, _dst):
        raise OSError("disk full")

    second = Manifest(first.run_id, "o", [])
    with pytest.raises(OSError, match="disk full"):
        save(second, root=tmp_path, replace=boom)
    assert manifest_file.read_text() == before
    assert load(first.run_id, root=tmp_path) == first
    # The failed attempt cleans up after itself rather than leaving a stray .tmp.
    assert [p.name for p in tmp_path.iterdir()] == [manifest_file.name]

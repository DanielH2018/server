"""`land.sh --detach` end to end, plus the unit rules of `land_lib/detach.py`.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_detach.py

The end-to-end half runs the shim as a process against the same `gh`/`git` stubs
`test_land_arm_merge_through_the_shim.py` uses, because what is under test is the wiring: the
flags reaching `Options`, the fork, the logfile and pid file the wait reads, and the CHILD
recording its own code and verdict. A unit test against a fake `Tools` cannot see any of that.
The wait itself is cc-wait's `land` source, covered in `test_land_probe.py`.

THE PROVEN PATH MUST STAY BYTE-IDENTICAL. `--detach` is in a script that lands every PR in
this repo, unattended, so `test_no_flags_reaches_the_same_landing_as_before` asserts a run
with neither flag never forks and never resolves `--since` for itself. That is the invariant
that makes the new mode safe to ship before it has been exercised on a real landing.
"""

import contextlib
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from deploy_tools.land_lib import land_probe
from deploy_tools.land_lib import detach

from lib.git_testing import scrubbed_env
from lib.proc_testing import fake_bin, path_with, run

_LAND_SH = Path(__file__).resolve().parents[2] / "land.sh"
BUSCTL_REFUSED = (
    "#!/bin/sh\necho 'busctl stubbed by the land test harness' >&2\nexit 1\n"
)

_GH_STUB = """#!/bin/sh
case "$*" in
  *"--json state,title"*)  printf '{"state":"MERGED","title":"t"}\\n' ;;
  *mergeCommit*)           printf '{"mergeCommit":{"oid":"1f0e7c4a9b2d5e6f8a0c1b3d4e5f6071"}}\\n' ;;
  *changedFiles*)          printf '{"files":[],"changedFiles":0}\\n' ;;
  *)                       printf '{"headRefOid":"5d3c1b0a9f8e7d6c5b4a39281706f5e4"}\\n' ;;
esac
"""

_GIT_STUB = """#!/bin/sh
printf '%s\\t%s\\n' "$PWD" "$*" >> "{calls}/git-calls"
case "$*" in
  "rev-parse origin/master") printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\n' ;;
esac
"""


def _slow_first_call_gh(tmp_path: Path) -> str:
    once = f'mkdir "{tmp_path}/gh-slept" 2>/dev/null && sleep 3\ncase "$*" in'
    return _GH_STUB.replace('case "$*" in', once, 1)


def _env(tmp_path: Path, gh: str = _GH_STUB) -> dict[str, str]:
    bin_dir = fake_bin(
        tmp_path / "bin",
        gh=gh,
        git=_GIT_STUB.replace("{calls}", str(tmp_path)),
        # Refused so a run of this suite inside a fan-out unit creates no real scope.
        busctl=BUSCTL_REFUSED,
    )
    (tmp_path / "git-calls").touch()
    job_dir = tmp_path / "job"
    (job_dir / "tmp").mkdir(parents=True)
    return {
        # `git commit` exports GIT_DIR and GIT_INDEX_FILE to its hooks, and a test inheriting them
        # writes the real repo.
        **scrubbed_env(),
        "PATH": path_with(bin_dir),
        "LAND_PRIMARY": str(tmp_path),
        detach.LOG_DIR_ENV: str(job_dir),
    }


def _run(tmp_path: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    """Run the shim, and return once any landing it detached has ended.

    pytest deletes a passing test's `tmp_path`, and the stubs in it. A detached landing that
    outlives its test then calls the real `busctl`, which leakguard blames on the next test.
    """
    result = subprocess.run(
        ["bash", str(_LAND_SH), "--pr", "939", *flags],
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=180,
    )
    for log in _logs(tmp_path):
        assert _recorded(log) is not None, log.read_text()
    return result


def _git_argv(tmp_path: Path) -> list[str]:
    lines = (tmp_path / "git-calls").read_text().splitlines()
    return [line.partition("\t")[2] for line in lines]


def _logs(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "job" / "tmp").glob("land939-*.log"))


def _recorded(log: Path, timeout_s: float = 60) -> int | None:
    """The landing's recorded exit code, once it has written it."""
    deadline = time.monotonic() + timeout_s
    while detach.recorded_code(log) is None and time.monotonic() < deadline:
        time.sleep(0.1)
    return detach.recorded_code(log)


def test_the_land_source_reads_the_childs_verdict_and_code(tmp_path):
    """What `cc-wait land 939` reads: the child's own code, and its verdict as the detail."""
    result = _run(tmp_path, "--detach")

    assert result.returncode == 0, result.stderr
    # Assert the count: a glob that stops matching returns empty and a check over nothing never
    # runs.
    logs = _logs(tmp_path)
    assert len(logs) == 1, logs
    assert _recorded(logs[0]) == 0, logs[0].read_text()
    reading = land_probe.read(logs[0])
    assert reading.state == land_probe.State.LANDED
    assert reading.detail.startswith("VERDICT: nothing-to-deploy (PR #939")


def test_detach_returns_at_once_and_names_the_wait(tmp_path):
    """The log and the pid file exist on return, so a wait chained after it finds THIS landing."""
    result = _run(tmp_path, "--detach")

    assert result.returncode == 0, result.stderr
    [log] = _logs(tmp_path)
    assert f"wait: cc-wait land 939 --log {log}" in result.stdout
    assert "VERDICT:" not in result.stdout
    assert detach.recorded_pid(log) is not None


def test_detach_resolves_since_from_origin_master_itself(tmp_path):
    """The `git rev-parse origin/master` the skill asked the caller to run first."""
    _run(tmp_path, "--detach")
    assert "rev-parse origin/master" in _git_argv(tmp_path)


def test_no_flags_reaches_the_same_landing_as_before(tmp_path):
    """The invariant that makes `--detach` safe to add to the script that lands every PR.

    Neither flag: no fork, no logfile, no `--since` resolved for the caller, and the verdict
    on this process's own stdout.
    """
    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "VERDICT: nothing-to-deploy" in result.stdout
    assert "land --detach" not in result.stdout
    assert _logs(tmp_path) == []
    assert "rev-parse origin/master" not in _git_argv(tmp_path)


def test_detach_refuses_a_second_landing_of_a_live_pr_before_it_forks(tmp_path):
    """The detached landing holds the lock its caller took, and the second caller reads why."""
    env = _env(tmp_path, gh=_slow_first_call_gh(tmp_path))
    argv = ["bash", str(_LAND_SH), "--pr", "939", "--detach"]
    first = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=180)
    assert first.returncode == 0, first.stderr
    [log] = _logs(tmp_path)

    second = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=180)

    try:
        assert second.returncode == 75, second.stdout + second.stderr
        result, verdict = second.stdout.rstrip().splitlines()[-2:]
        assert result.startswith(
            "LAND-RESULT: verdict=refused cause=landing-live exit=75 pr=939 "
        )
        assert f"pid {detach.recorded_pid(log)}, " in verdict
        assert verdict.endswith(f"Wait on it with `cc-wait land 939 --log {log}`)")
        assert _logs(tmp_path) == [log]
    finally:
        assert _recorded(log) == 0, log.read_text()
    # The first landing has ended, so nothing refuses the next.
    third = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=180)
    assert third.returncode == 0, third.stdout + third.stderr
    assert _recorded(_logs(tmp_path)[-1]) == 0


def _descendants(root: int) -> set[int]:
    """Every live pid below `root`, found by parent pid -- the walk a harness timeout does."""
    children: dict[int, list[int]] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        children.setdefault(int(fields[1]), []).append(int(stat.parent.name))
    found, todo = set(), [root]
    while todo:
        for child in children.get(todo.pop(), []):
            found.add(child)
            todo.append(child)
    return found


def _cmdline(pid: int) -> str:
    """`pid`'s command line, or empty once it has gone."""
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except OSError:
        return ""


def _full_pipe() -> tuple[int, int]:
    """A pipe with no room left: a blocking write to its write end waits until it is read."""
    read_end, write_end = os.pipe()
    os.set_blocking(write_end, False)
    # Capacity is not guaranteed to be 64 KiB, so fill in blocks and then byte by byte.
    for chunk in (b"x" * 4096, b"x"):
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(write_end, chunk)
    os.set_blocking(write_end, True)
    return read_end, write_end


def test_killing_the_callers_whole_tree_leaves_the_landing_running_to_its_verdict(
    tmp_path,
):
    """A harness timeout killed the waiting call and the landing died with it.

    The kill here is both halves of what a harness does: the caller's process group and every
    descendant found by parent pid. `setsid` alone survives the first and not the second, so
    this goes red on a landing that is merely a child in its own session.

    The second half only reaches a setsid-only child while `land.py` is alive to be its parent;
    once `land.py` exits, the child reparents to init and leaves the walk. So
    the caller's stdout is a pipe with no room left. `land.py` writes the pid file, then
    blocks in its announcement, and stays alive across the walk and the kill. The pid file
    therefore stands in for the announcement line, which can never be read here.
    """
    # A slow first `gh` call holds the landing open long enough to kill the caller under it.
    read_end, write_end = _full_pipe()
    caller = subprocess.Popen(
        ["bash", "-c", f'"{_LAND_SH}" --pr 939 --detach && sleep 30'],
        env=_env(tmp_path, gh=_slow_first_call_gh(tmp_path)),
        stdout=write_end,
        start_new_session=True,
    )
    os.close(write_end)
    landing_pid = None
    try:
        deadline = time.monotonic() + 60
        while not _logs(tmp_path) and time.monotonic() < deadline:
            time.sleep(0.05)
        [log] = _logs(tmp_path)
        while detach.recorded_pid(log) is None and time.monotonic() < deadline:
            time.sleep(0.05)
        landing_pid = detach.recorded_pid(log)
        assert landing_pid is not None, "land.py never recorded the landing's pid"
        tree = _descendants(caller.pid)
        assert any("land.py" in _cmdline(pid) for pid in tree), tree
        with contextlib.suppress(ProcessLookupError):
            os.killpg(caller.pid, signal.SIGKILL)
        for pid in tree:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        caller.wait(timeout=10)

        # Wait for the exit code as well as the verdict: the landing prints VERDICT and only then
        # writes its `.rc`.
        deadline = time.monotonic() + 60
        while (
            detach.verdict_in(log) is None or detach.recorded_code(log) is None
        ) and time.monotonic() < deadline:
            time.sleep(0.2)
        verdict = detach.verdict_in(log) or ""
        assert verdict.startswith("VERDICT: nothing-to-deploy (PR #939"), (
            log.read_text()
        )
        assert detach.recorded_code(log) == 0
    finally:
        if landing_pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(landing_pid, signal.SIGKILL)
        caller.kill()
        caller.wait()
        os.close(read_end)


def _user_manager_reachable() -> bool:
    try:
        probe = subprocess.run(
            ["systemctl", "--user", "show", "--property=Version"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return False
    return probe.returncode == 0


@pytest.mark.skipif(
    not _user_manager_reachable(),
    reason="needs a systemd user manager to start and stop a unit; CI runners have none",
)
def test_stopping_the_callers_unit_leaves_the_landing_running_to_its_verdict(tmp_path):
    """`systemctl --user stop fanout-<n>` killed the cgroup its landing sat in.

    The caller runs in a real transient user unit, the shape `fanout_lib/launch.py` gives a
    batch, and the unit is stopped while the landing waits on a slow `gh`. A landing that
    stayed in the unit's cgroup dies with it and never records an exit code.
    """
    env_file = tmp_path / "caller-env.json"
    env = _env(tmp_path, gh=_slow_first_call_gh(tmp_path))
    # The real busctl, which is the whole subject here.
    (tmp_path / "bin" / "busctl").unlink()
    env_file.write_text(json.dumps(env))
    # The unit gets systemd's environment, not this one: the caller re-enters this one itself.
    launcher = (
        "import json, sys, os; "
        "os.execve('/bin/bash', ['bash', *sys.argv[2:]], json.load(open(sys.argv[1])))"
    )
    unit = f"test-land-detach-{uuid.uuid4().hex[:12]}.service"
    started = subprocess.run(
        [
            "systemd-run",
            "--user",
            "--quiet",
            "--unit",
            unit,
            "--",
            sys.executable,
            "-c",
            launcher,
            str(env_file),
            "-c",
            # The chained form a session runs, with `sleep` standing in for the cc-wait wait.
            f'"{_LAND_SH}" --pr 939 --detach && sleep 60',
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert started.returncode == 0, started.stderr
    log = None
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            logs = _logs(tmp_path)
            if logs and "detach: moved out of" in logs[0].read_text():
                log = logs[0]
                break
            time.sleep(0.1)
        assert log is not None, f"the landing never left {unit}: {_logs(tmp_path)}"
        assert f"detach: moved out of {unit}" in log.read_text()
        subprocess.run(["systemctl", "--user", "stop", unit], timeout=30, check=True)

        deadline = time.monotonic() + 60
        while detach.recorded_code(log) is None and time.monotonic() < deadline:
            time.sleep(0.2)
        assert detach.recorded_code(log) == 0, log.read_text()
        assert (detach.verdict_in(log) or "").startswith(
            "VERDICT: nothing-to-deploy (PR #939"
        ), log.read_text()
    finally:
        subprocess.run(
            ["systemctl", "--user", "stop", unit], capture_output=True, timeout=30
        )
        subprocess.run(
            ["systemctl", "--user", "reset-failed", unit],
            capture_output=True,
            timeout=30,
        )
        if log is not None:
            scope = re.search(r"systemctl --user stop (\S+\.scope)", log.read_text())
            if scope:
                subprocess.run(
                    ["systemctl", "--user", "stop", scope.group(1)],
                    capture_output=True,
                    timeout=30,
                )


def test_the_log_name_leads_with_the_pr_number(tmp_path):
    """`fanout_lib/status.py` globs `land*.log` to find a batch's landing."""
    path = detach.log_path("2853", log_dir=tmp_path)
    assert path.name.startswith("land2853-") and path.suffix == ".log"
    assert path.parent == tmp_path


def test_two_landings_started_in_one_second_get_a_log_each(tmp_path):
    first = detach.log_path("7", log_dir=tmp_path)
    second = detach.log_path("7", log_dir=tmp_path)
    # Sorted by name, the later landing's log is still the newest, which `cc-wait land` reads.
    assert sorted(tmp_path.glob("land7-*.log")) == [first, second]
    assert first != second


def test_the_log_dir_follows_claude_job_dir(monkeypatch, tmp_path):
    monkeypatch.setenv(detach.LOG_DIR_ENV, str(tmp_path))
    assert detach.log_path("7").parent == tmp_path / "tmp"


def test_the_log_dir_falls_back_outside_a_claude_session(monkeypatch):
    """The reject half: the flag has to work from a plain shell and from a systemd unit.

    One directory per user, so a directory another user created under a private umask never
    refuses this user's log.
    """
    monkeypatch.delenv(detach.LOG_DIR_ENV, raising=False)
    user = pwd.getpwuid(os.geteuid()).pw_name
    assert detach.default_log_dir() == detach.FALLBACK_LOG_DIR.with_name(
        f"{detach.FALLBACK_LOG_DIR.name}-{user}"
    )


def test_a_batchs_log_dir_is_its_own_directory_outside_the_worktree(monkeypatch):
    """A batch's readers glob `land*.log`, so a session's `$CLAUDE_JOB_DIR` must not move it."""
    monkeypatch.setenv(detach.LOG_DIR_ENV, "/somewhere/else")
    monkeypatch.delenv(detach.LOG_ROOT_ENV, raising=False)
    worktree = "/home/ubuntu/server/.claude/worktrees/fanout-4602"
    user = pwd.getpwuid(os.geteuid()).pw_name
    expected = detach.FALLBACK_LOG_DIR.with_name(
        f"{detach.FALLBACK_LOG_DIR.name}-{user}"
    )
    assert detach.batch_log_path(worktree) == expected / "server-fanout-4602"


def test_two_repos_batches_of_one_id_get_two_directories():
    """Batch ids are issue numbers, which collide across repos."""
    server = "/home/ubuntu/server/.claude/worktrees/fanout-763"
    dotfiles = "/home/ubuntu/.local/share/chezmoi/.claude/worktrees/fanout-763"
    assert detach.batch_log_path(server) != detach.batch_log_path(dotfiles)


def test_a_batch_log_dir_that_is_absent_or_ours_is_returned(monkeypatch, tmp_path):
    monkeypatch.setenv(detach.LOG_ROOT_ENV, str(tmp_path))
    worktree = tmp_path / "server" / ".claude" / "worktrees" / "fanout-1"
    assert detach.batch_log_dir(worktree) == detach.batch_log_path(worktree)
    detach.batch_log_path(worktree).mkdir()
    assert detach.batch_log_dir(worktree) == detach.batch_log_path(worktree)


@pytest.mark.parametrize("kind", ["symlink", "file", "foreign-owner"])
def test_a_batch_log_dir_that_is_not_ours_is_refused(kind, monkeypatch, tmp_path):
    monkeypatch.setenv(detach.LOG_ROOT_ENV, str(tmp_path))
    worktree = tmp_path / "server" / ".claude" / "worktrees" / "fanout-1"
    path = detach.batch_log_path(worktree)
    if kind == "symlink":
        (tmp_path / "planted").mkdir()
        path.symlink_to(tmp_path / "planted")
    elif kind == "file":
        path.write_text("")
    else:
        path.mkdir()
        monkeypatch.setattr(os, "geteuid", lambda: os.stat(path).st_uid + 1)
    with pytest.raises(detach.UntrustedLogDir, match="not a directory this user owns"):
        detach.batch_log_dir(worktree)


def test_the_tmp_age_rule_removes_a_batch_log_past_the_bound_and_keeps_a_younger_one(
    tmp_path, monkeypatch
):
    """The 10 days of `docs/deploy/landing/landing.md` are the distro's `q /tmp` rule.

    The rule's age field is the bound. An age of 0 stands for a log past it, as in
    `hosts/tests/claude_code/test_claude_tmp_age.py`.
    """
    tmpfiles = shutil.which("systemd-tmpfiles")
    conf = Path("/usr/lib/tmpfiles.d/tmp.conf")
    rule = (
        [f.split() for f in conf.read_text().splitlines() if f.startswith("q /tmp ")]
        if conf.is_file()
        else []
    )
    if tmpfiles is None or not rule:
        pytest.skip("this host has no systemd-tmpfiles `q /tmp` rule")
    assert rule[0][5] == "10d"
    root = tmp_path / "root"
    monkeypatch.setenv(detach.LOG_ROOT_ENV, str(root / "tmp" / "landings"))
    log = detach.log_path("4000", detach.batch_log_path(root / "fanout-9"))

    def clean(age: str) -> None:
        conf_file = tmp_path / f"{age}.conf"
        conf_file.write_text(f"e /tmp - - - {age}\n")
        run([tmpfiles, f"--root={root}", "--clean", str(conf_file)], check=True)

    clean(rule[0][5])
    assert log.exists()
    clean("0")
    assert not log.exists()


def test_the_verdict_is_read_out_of_the_log(tmp_path):
    log = tmp_path / "land7.log"
    log.write_text("  == 4/6 deploying\nVERDICT: settled (PR #7, tags: sonarr)\n")
    assert detach.verdict_in(log) == "VERDICT: settled (PR #7, tags: sonarr)"


@pytest.mark.parametrize(
    "text",
    [
        "  == 4/6 deploying\nno verdict here\n",
        # Indented, so not the landing's own line: `say()` prints two-space progress lines.
        "  VERDICT: settled (x)\n",
    ],
)
def test_a_log_with_no_verdict_line_reads_as_none(tmp_path, text):
    """The reject half: a landing must print a verdict."""
    log = tmp_path / "land7.log"
    log.write_text(text)
    assert detach.verdict_in(log) is None


def test_an_unreadable_log_reads_as_none(tmp_path):
    assert detach.verdict_in(tmp_path / "absent.log") is None


def test_a_landing_stopped_by_sigterm_records_its_code_and_why(tmp_path):
    """A session SIGTERM'd three landings of #10458, and none left a `.rc` or a reason."""
    hung_gh = _GH_STUB.replace(
        'case "$*" in', f'touch "{tmp_path}/gh-called"\nsleep 60\ncase "$*" in', 1
    )
    started = subprocess.run(
        ["bash", str(_LAND_SH), "--pr", "939", "--detach"],
        env=_env(tmp_path, gh=hung_gh),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert started.returncode == 0, started.stderr
    [log] = _logs(tmp_path)
    pid = detach.recorded_pid(log)
    assert pid is not None
    try:
        deadline = time.monotonic() + 60
        while not (tmp_path / "gh-called").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        os.kill(pid, signal.SIGTERM)
        assert _recorded(log) == 128 + signal.SIGTERM, log.read_text()
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    assert (
        detach.error_in(log) == "land: stopped by SIGTERM before it reached a verdict"
    )


def test_fork_creates_the_log_before_the_landing_can_open_it(tmp_path):
    """The landing never starts, so only the parent's own `touch` can have made the log."""
    log = tmp_path / "land7-20260101-000000.log"

    assert detach.fork(log, lambda: 0, spawn=lambda body: 4242) == 4242

    assert log.exists()
    assert detach.recorded_pid(log) == 4242

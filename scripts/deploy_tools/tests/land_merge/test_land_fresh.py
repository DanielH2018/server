"""`land.sh` lands from a checkout of origin/master it makes, moves and removes.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_fresh.py
"""

import dataclasses
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import NoReturn

import pytest

from _land_fakes import PRIMARY, Fakes, annotations, build_tools, make_landing
from deploy_tools.land_lib import classify, fresh, pr_lock, turn
from deploy_tools.land_lib.options import HERE_ENV, Options
from lib import git_testing
from lib.detach_fork import alive
from lib.git_testing import commit, init_repo
from lib.import_closure import closure
from lib.repo_paths import REPO


@pytest.fixture
def primary(tmp_path: Path) -> Path:
    """A clone whose origin/master moved after the clone, so only a fetch reaches the tip."""
    upstream = init_repo(tmp_path / "upstream")
    commit(upstream, "old", **{"reader.py": "v1"})
    git_testing.git(tmp_path, "clone", "-q", str(upstream), str(tmp_path / "primary"))
    commit(upstream, "move the layout", **{"reader.py": "v2"})
    return tmp_path / "primary"


@pytest.fixture(autouse=True)
def cache_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path / "home" / ".cache"


def _exits(rc: int) -> subprocess.Popen:
    """A started child landing that ends with `rc`."""
    return subprocess.Popen([sys.executable, "-c", f"raise SystemExit({rc})"])


def _child(seen: list):
    def popen(argv, env, **_inherit):
        checkout = Path(argv[0]).parents[2]
        assert env[fresh.CHILD_ENV]
        seen.append((argv, (checkout / "reader.py").read_text(), checkout))
        return _exits(75)

    return popen


def test_a_fresh_landing_runs_land_sh_from_a_checkout_of_the_fetched_tip(
    primary, cache_home
):
    seen: list = []
    rc = fresh.land_fresh(primary, ["--pr", "7"], popen=_child(seen))
    ((argv, reader, checkout),) = seen
    assert rc == 75
    assert argv[1:] == ["--pr", "7"] and argv[0].endswith(fresh.LAND_SH)
    assert reader == "v2"
    # On disk, not in /tmp.
    assert checkout.parent == cache_home / "homelab" / "land-fresh"
    assert not checkout.exists()
    listed = git_testing.git(primary, "worktree", "list").stdout
    assert str(checkout) not in listed


def test_the_fetch_leaves_another_landings_half_made_worktree_entry(primary):
    """Git 2.56 prunes such an entry by default, so the config pins that on an older git."""
    for key, value in (
        ("maintenance.strategy", "geometric"),
        ("maintenance.autoDetach", "false"),
    ):
        git_testing.git(primary, "config", key, value)
    half_made = primary / ".git" / "worktrees" / "half-made"
    half_made.mkdir(parents=True)
    seen: list = []

    def popen(_argv, **_inherit):
        seen.append(half_made.is_dir())
        return _exits(0)

    fresh.land_fresh(primary, ["--pr", "7"], popen=popen)
    assert seen == [True]


# Stands in for the checkout's landing: it traps SIGTERM and, once the landing that started it
# is waiting on it, sends that landing SIGTERM. When the signal comes back it sends a second
# one, as an impatient caller would, and records whether its checkout outlived its unwind.
_STOPPED_CHILD = """
import os, signal, sys, time
checkout, record = sys.argv[1], sys.argv[2]

def stop(signum, _frame):
    os.kill(os.getppid(), signal.SIGTERM)
    time.sleep(0.5)
    open(record, "w").write(f"{signal.Signals(signum).name} {os.path.isdir(checkout)}")
    sys.exit(7)

signal.signal(signal.SIGTERM, stop)
time.sleep(0.5)
os.kill(os.getppid(), signal.SIGTERM)
time.sleep(30)
"""

# Stands in for a checkout's landing that ignores SIGTERM, under a `uv` that would leave it
# behind: it starts a grandchild, records the grandchild's pid, then stops its parent.
_DEAF_CHILD = """
import os, signal, subprocess, sys, time
record = sys.argv[2]
signal.signal(signal.SIGTERM, signal.SIG_IGN)
grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
open(record, "w").write(str(grandchild.pid))
time.sleep(0.5)
os.kill(os.getppid(), signal.SIGTERM)
time.sleep(30)
"""


def _real_child(script: str, *args: str):
    started: list = []

    def popen(argv, **inherit):
        checkout = Path(argv[0]).parents[2]
        child = subprocess.Popen(
            [sys.executable, "-c", script, str(checkout), *args], **inherit
        )
        started.append((checkout, child))
        return child

    return popen, started


def test_a_stopped_landing_passes_the_signal_to_its_child_before_removing_its_checkout(
    primary, tmp_path
):
    record = tmp_path / "child-stop"
    popen, started = _real_child(_STOPPED_CHILD, str(record))

    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(fresh.Stopped):
        fresh.land_fresh(primary, ["--pr", "7"], popen=popen)
    [(checkout, child)] = started
    assert record.read_text() == "SIGTERM True"
    assert child.returncode == 7
    assert not checkout.exists()
    assert signal.getsignal(signal.SIGTERM) is before


def test_a_stop_while_the_landing_starts_ends_that_landing(primary):
    popen, started = _real_child("import time; time.sleep(30)")

    def stopped_popen(argv, **inherit):
        child = popen(argv, **inherit)
        signal.raise_signal(signal.SIGTERM)
        return child

    with pytest.raises(fresh.Stopped):
        fresh.land_fresh(primary, ["--pr", "7"], popen=stopped_popen)
    [(checkout, child)] = started
    assert child.returncode == -signal.SIGTERM
    assert not checkout.exists()


def test_a_child_that_outlasts_the_stop_wait_is_killed_with_everything_under_it(
    primary, tmp_path
):
    record = tmp_path / "grandchild-pid"
    popen, started = _real_child(_DEAF_CHILD, str(record))

    with pytest.raises(fresh.Stopped):
        fresh.land_fresh(primary, ["--pr", "7"], popen=popen, stop_wait_s=0.5)
    [(_, child)] = started
    assert child.returncode == -signal.SIGKILL
    grandchild = int(record.read_text())
    deadline = time.monotonic() + 10
    while alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(grandchild)


def _leftover_checkout(primary: Path, cache_home: Path, name: str) -> Path:
    path = cache_home / "homelab" / "land-fresh" / f"{fresh.CHECKOUT_PREFIX}{name}"
    path.parent.mkdir(parents=True, exist_ok=True)
    git_testing.git(primary, "worktree", "add", "-q", "--detach", str(path), "HEAD")
    return path


def test_a_checkout_no_landing_holds_is_swept_is_flagged(primary, cache_home):
    dead = _leftover_checkout(primary, cache_home, "killed")
    swept = fresh.sweep_dead_checkouts(primary, dead.parent)
    assert swept == [dead]
    assert not dead.exists()
    assert str(dead) not in git_testing.git(primary, "worktree", "list").stdout


def test_a_checkout_a_live_landing_holds_is_kept_is_clean(primary, cache_home):
    live = _leftover_checkout(primary, cache_home, "live")
    fd = os.open(live, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert fresh.sweep_dead_checkouts(primary, live.parent) == []
    finally:
        os.close(fd)
    assert live.exists()


def test_a_checkout_git_could_not_make_lands_nothing(tmp_path):
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    seen: list = []
    with pytest.raises(fresh.CheckoutFailed, match="git fetch"):
        fresh.land_fresh(not_a_repo, ["--pr", "7"], popen=_child(seen))
    assert seen == []


def test_the_child_argv_drops_detach_and_keeps_the_resolved_since():
    got = fresh.child_argv(["--pr", "7", "--detach", "--arm-merge"], "abc")
    assert got == ["--pr", "7", "--arm-merge", "--since", "abc"]


_LANDING = ["--pr", "999", "--arm-merge", "--await-merge"]


def test_land_sh_starts_the_landing_in_the_checkout_and_records_no_ending(
    land_run, monkeypatch, tmp_path
):
    monkeypatch.delenv(HERE_ENV)
    asked = [*_LANDING, "--verdict-file", str(tmp_path / "verdict")]
    rc, out, _, calls, logline = land_run(asked, Fakes(fresh_rc=75))
    assert rc == 75
    assert [c[:2] for c in calls if c[0] != "logger"] == [
        ("fresh_landing", (PRIMARY, asked))
    ]
    assert "VERDICT:" not in out and logline == ""
    assert (tmp_path / "verdict").read_text().startswith("PENDING")


def test_the_landing_in_the_checkout_passes_the_pr_lock_its_starter_holds(monkeypatch):
    from deploy_tools import land

    monkeypatch.delenv(HERE_ENV)
    seen: list = []

    def fresh_landing(primary, argv):
        seen.append(pr_lock.take("999", "daniel-box"))
        # Another landing of the PR names no held PR.
        del os.environ[pr_lock.HELD_ENV]
        seen.append(pr_lock.take("999", "daniel-box"))
        os.environ[pr_lock.HELD_ENV] = "999"
        return 0

    tools, _ = build_tools(Fakes())
    land.main(_LANDING, tools=dataclasses.replace(tools, fresh_landing=fresh_landing))
    child, other = seen
    assert child is None
    assert isinstance(other, pr_lock.Holder) and other.pid == str(os.getpid())


def test_a_landing_whose_checkout_cannot_be_made_ends_refused_and_records_it(
    land_run, monkeypatch, verdict_record
):
    """No landing started, so nothing else prints or records this PR's verdict."""
    monkeypatch.delenv(HERE_ENV)
    fakes = Fakes(fresh_fails="git fetch: offline")
    rc, out, _, _, logline = land_run(_LANDING, fakes)
    assert rc == 1
    result, verdict = out.rstrip().splitlines()[-2:]
    assert " cause=read-failed " in result and result.endswith(" next=rerun")
    assert "git fetch: offline; nothing is merged" in verdict
    assert "verdict=refused" in logline
    assert "refused" in verdict_record.read_text()


@pytest.fixture
def checkout(primary: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A landing's own checkout at the clone's old master, whose upstream has moved."""
    path = primary.parent / "checkout"
    git_testing.git(primary, "worktree", "add", "-q", "--detach", str(path), "HEAD")
    monkeypatch.setenv(fresh.CHILD_ENV, "1")
    return path


def _on_master(checkout: Path, **files: str) -> str:
    """A commit upstream, fetched into `checkout` but not checked out there."""
    sha = commit(checkout.parent / "upstream", "a later merge", **files)
    git_testing.git(checkout, "fetch", "-q", "origin", "master")
    return sha


def test_only_a_missing_change_to_landing_code_puts_a_checkout_behind(
    checkout, monkeypatch
):
    docs = _on_master(checkout, **{"docs/x.md": "v1", "scripts/lib/tests/t.py": "v1"})
    assert fresh.behind(docs, checkout) is False
    code = _on_master(checkout, **{"scripts/lib/reader.py": "v1"})
    assert fresh.behind(code, checkout) is True
    assert fresh.behind("0" * 40, checkout) is None
    git_testing.git(checkout, "checkout", "-q", "--detach", code)
    assert fresh.behind(docs, checkout) is False
    # Without a checkout of its own a landing can move nothing, so it is never behind.
    monkeypatch.delenv(fresh.CHILD_ENV)
    assert fresh.behind("0" * 40, checkout) is False


def test_every_file_the_landing_imports_lies_in_the_paths_behind_compares():
    config = tomllib.loads((REPO / "pyproject.toml").read_text())
    roots = config["tool"]["pytest"]["ini_options"]["pythonpath"]
    imported = closure(
        REPO / "scripts/deploy_tools/land.py",
        [REPO / root for root in roots],
        installed=("yaml", "jinja2", "pydantic"),
    )
    listed = git_testing.git(REPO, "ls-files", "--", *fresh.CODE_PATHS).stdout.split()
    files = {str(path.relative_to(REPO)) for path in imported.values()}
    # The first is imported inside a function only; the second lies outside `scripts`.
    assert {"scripts/lib/inventory_lists.py", "hosts/lib/ci_verdict.py"} <= files
    assert files - set(listed) == set()


# The landing master holds: it prints how it was started, and whether the turn is still locked.
_MASTERS_LAND_SH = """#!/usr/bin/env bash
echo "$$ $* ledger=$LAND_PARENT_LEDGER"
flock -n "$TURN_LOCK" true && echo free || echo locked
"""

_RENEWS = """
import os, sys
from pathlib import Path
from deploy_tools.land_lib import fresh, turn
held = turn.try_take(Path(os.environ["TURN_LOCK"]))
print(os.getpid(), flush=True)
fresh.renew(["--pr", "7"], "elapsed=900", held.fd, root=Path(sys.argv[1]))
"""


def test_a_renewed_landing_is_masters_code_in_the_same_process_with_the_turn_held(
    checkout, tmp_path
):
    upstream = checkout.parent / "upstream"
    script = upstream / fresh.LAND_SH
    script.parent.mkdir(parents=True)
    script.touch(mode=0o755)
    commit(upstream, "the landing", **{fresh.LAND_SH: _MASTERS_LAND_SH})
    env = {
        **git_testing.scrubbed_env(),
        "PYTHONPATH": str(REPO / "scripts"),
        "TURN_LOCK": str(tmp_path / "turn.lock"),
    }
    ran = subprocess.run(
        [sys.executable, "-c", _RENEWS, str(checkout)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    pid, started, turn_is = ran.stdout.splitlines()
    assert started == f"{pid} --pr 7 ledger=elapsed=900"
    assert turn_is == "locked"
    # The process is gone, and the turn with it.
    assert turn.try_take(tmp_path / "turn.lock") is not None


def test_a_checkout_that_cannot_move_starts_nothing(checkout):
    (checkout / "reader.py").write_text("an edit master's change would overwrite")

    def starts(*args) -> NoReturn:
        raise AssertionError(f"started {args}")

    with pytest.raises(fresh.CheckoutFailed, match="git checkout"):
        fresh.renew(["--pr", "7"], "", root=checkout, execve=starts)


def _renewing(tools, tmp_path: Path):
    """`tools` for a landing that holds the turn and finds its code older than master's."""
    held = turn.try_take(tmp_path / "turn.lock")
    assert held is not None

    def renews(*args, **kwargs):
        raise fresh.Renew("its code lags master", turn_fd=held.fd)

    return dataclasses.replace(tools, gh_json=renews), held.fd


_OPTS = Options(pr="999", primary=PRIMARY, arm_merge=True, await_merge=True)


def test_a_landing_that_renews_goes_on_with_its_arguments_and_records_no_ending(
    tmp_path,
):
    """The renewed landing records the ending, which a write here would replace."""
    from deploy_tools import land

    tools, calls = build_tools(Fakes(fresh_rc=75))
    tools, fd = _renewing(tools, tmp_path)
    assert land._land(_OPTS, tools, None, _LANDING) == 75
    [(argv, so_far, turn_fd)] = [args for op, args, _ in calls if op == "renew"]
    assert (argv, turn_fd) == (_LANDING, fd)
    assert so_far.startswith("elapsed=") and "merged" not in so_far
    assert _states(calls)[-1] == "handed-off"
    assert not annotations(calls)


def test_a_renewal_that_fails_ends_refused_and_frees_the_turn(
    tmp_path, capsys, verdict_record
):
    from deploy_tools import land

    tools, calls = build_tools(Fakes(fresh_fails="git fetch: offline"))
    tools, _ = _renewing(tools, tmp_path)
    assert land._land(_OPTS, tools, None, _LANDING) == 1
    out = capsys.readouterr().out
    assert "VERDICT: refused" in out and " cause=read-failed " in out
    assert "git fetch: offline; nothing is merged" in out
    [logline] = annotations(calls)
    assert "verdict=refused" in logline
    assert "refused" in verdict_record.read_text()
    assert turn.try_take(tmp_path / "turn.lock") is not None


def _states(calls) -> list[str]:
    """The state in each state record written, in order."""
    return [json.loads(args[1])["state"] for op, args, _ in calls if op == "record"]


def test_a_renewed_landing_counts_its_merge_budgets_and_deadline_from_the_renewal(
    monkeypatch,
):
    from deploy_tools.land_lib import promotion, slots
    from deploy_tools.land_lib.landing import Landing

    monkeypatch.setenv(fresh.LEDGER_ENV, "elapsed=100000")
    tools, _ = build_tools(Fakes())
    opts = Options(pr="999", primary=PRIMARY, merge_timeout=600, deadline=3600)
    ln = Landing(opts, tools)
    fresh.inherit_ledger(ln.ledger)
    assert slots._budget_left(ln) > 0
    assert (promotion.wait_cap(ln) or 0) > 0


@pytest.mark.parametrize(
    ("opts", "argv"),
    [
        (
            {"tags": "glance", "verdict_file": "/v"},
            {"--since": f"{'m' * 40}^1", "--tags": "glance", "--verdict-file": "/v"},
        ),
        ({"since": "pre"}, {"--since": "pre"}),
    ],
    ids=["no-since", "a-since"],
)
@pytest.mark.parametrize("behind", [True, None], ids=["older", "not-compared"])
def test_a_landing_that_merged_with_older_code_grades_with_masters_and_merges_nothing(
    opts, argv, behind
):
    ln, _ = make_landing(
        Fakes(behind=behind), arm_merge=True, await_merge=True, ci_timeout=60, **opts
    )
    ln.merge_sha = "m" * 40
    with pytest.raises(fresh.Renew) as renewal:
        classify.grade_with_masters_code(ln)
    got = renewal.value.argv or []
    expected = {"--pr": "999", "--ci-timeout": "60", **argv}
    assert dict(zip(got[::2], got[1::2], strict=True)) == expected


@pytest.mark.parametrize(
    "read",
    [classify.grade_with_masters_code, classify.classify],
    ids=lambda r: r.__name__,
)
def test_only_a_landing_that_waited_for_its_merge_renews_to_grade(read):
    """The renewed landing waits for no merge, so it grades with what it has and ends."""
    fakes = Fakes(behind=True, declared_at=None)
    merged_it, _ = make_landing(fakes, await_merge=True)
    merged_it.merge_sha = "m" * 40
    with pytest.raises(fresh.Renew):
        read(merged_it)
    renewed, _ = make_landing(fakes)
    renewed.merge_sha = "m" * 40
    read(renewed)

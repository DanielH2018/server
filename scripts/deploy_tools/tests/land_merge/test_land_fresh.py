"""`land.sh --fresh` lands from a checkout of origin/master it makes and removes (#7933).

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
from pathlib import Path

import pytest

from _land_fakes import PRIMARY, Fakes, annotations, build_tools
from _land_turn_fakes import HEAD, MERGED, OPEN, START_VIEW
from deploy_tools.land_lib import fresh, handoff, pr_lock, turn
from deploy_tools.land_lib.options import Options
from lib import git_testing
from lib.detach_fork import alive
from lib.git_testing import commit, init_repo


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


def test_a_fresh_landing_runs_land_sh_from_a_checkout_of_the_fetched_tip(primary):
    seen: list = []
    rc = fresh.land_fresh(primary, ["--pr", "7"], popen=_child(seen))
    ((argv, reader, checkout),) = seen
    assert rc == 75
    assert argv[1:] == ["--pr", "7"] and argv[0].endswith(fresh.LAND_SH)
    assert reader == "v2"
    assert not checkout.exists()
    listed = git_testing.git(primary, "worktree", "list").stdout
    assert str(checkout) not in listed


def test_a_fresh_landing_handed_the_turn_inherits_its_descriptor(primary):
    seen: list = []

    def popen(argv, **inherit):
        seen.append(inherit)
        return _exits(0)

    fresh.land_fresh(primary, ["--pr", "7"], turn_fd=9, popen=popen)
    [inherit] = seen
    assert 9 in inherit["pass_fds"]
    assert inherit["env"][fresh.TURN_FD_ENV] == "9"


@dataclasses.dataclass(frozen=True)
class _HeldOverSsh:
    session: int | None
    log: Path | None = None


def test_a_fresh_landing_inherits_its_parents_pr_lock_session(primary):
    seen: list = []

    def popen(argv, **inherit):
        seen.append(inherit)
        return _exits(0)

    fresh.land_fresh(primary, ["--pr", "7"], pr_lock=_HeldOverSsh(11), popen=popen)
    [inherit] = seen
    assert 11 in inherit["pass_fds"]
    assert inherit["env"][fresh.PR_LOCK_FD_ENV] == "11"


def test_a_fresh_landing_is_told_its_detached_parents_log(primary, tmp_path):
    seen: list = []

    def popen(argv, **inherit):
        seen.append(inherit)
        return _exits(0)

    log = tmp_path / "land.log"
    fresh.land_fresh(primary, ["--pr", "7"], pr_lock=_HeldOverSsh(11, log), popen=popen)
    [inherit] = seen
    assert inherit["env"][fresh.PR_LOCK_LOG_ENV] == str(log)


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


def test_a_fresh_landing_is_told_its_parents_ledger(primary):
    seen: list = []

    def popen(argv, **inherit):
        seen.append(inherit)
        return _exits(0)

    parent = "elapsed=900 turn_wait=540 serial_wait=0 yield_wait=0"
    fresh.land_fresh(primary, ["--pr", "7"], parent=parent, popen=popen)
    [inherit] = seen
    assert inherit["env"][fresh.LEDGER_ENV] == parent


def test_the_fresh_checkout_goes_in_the_cache_on_disk_not_tmp(primary, cache_home):
    seen: list = []
    fresh.land_fresh(primary, ["--pr", "7"], popen=_child(seen))
    ((_, _, checkout),) = seen
    assert checkout.parent == cache_home / "homelab" / "land-fresh"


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
    running: list = []
    with pytest.raises(fresh.Stopped):
        fresh.land_fresh(
            primary, ["--pr", "7"], popen=popen, on_start=lambda: running.append(True)
        )
    [(checkout, child)] = started
    assert running == [True]
    assert record.read_text() == "SIGTERM True"
    assert child.returncode == 7
    assert not checkout.exists()
    assert signal.getsignal(signal.SIGTERM) is before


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


def test_land_fresh_reports_a_checkout_it_could_not_make(capsys):
    from deploy_tools import land

    tools, _ = build_tools(Fakes(fresh_fails="git fetch: offline"))
    rc = land.main(["--pr", "999", "--fresh"], tools=tools)
    assert rc == 1
    assert "git fetch: offline; nothing was landed" in capsys.readouterr().err


def test_the_child_argv_drops_fresh_and_detach_and_keeps_the_resolved_since():
    got = fresh.child_argv(["--pr", "7", "--fresh", "--detach", "--arm-merge"], "abc")
    assert got == ["--pr", "7", "--arm-merge", "--since", "abc"]


def test_the_child_argv_keeps_a_since_the_caller_gave():
    got = fresh.child_argv(["--pr", "7", "--since", "pre", "--fresh"], "abc")
    assert got == ["--pr", "7", "--since", "pre"]


def test_land_hands_a_fresh_landing_to_the_checkout_and_annotates_nothing():
    from deploy_tools import land

    tools, calls = build_tools(Fakes())
    handed: list = []

    def fresh_landing(primary, argv, pr_lock):
        handed.append((argv, pr_lock))
        return 75

    tools = dataclasses.replace(tools, fresh_landing=fresh_landing)
    rc = land.main(
        ["--pr", "999", "--arm-merge", "--await-merge", "--fresh"], tools=tools
    )
    assert rc == 75
    [(argv, lock)] = handed
    assert argv == ["--pr", "999", "--arm-merge", "--await-merge"]
    assert isinstance(lock, pr_lock.Held)
    assert not annotations(calls)
    assert not [c for c in calls if c[0] == "gh"]


def test_land_runs_a_handed_over_turn_from_a_fresh_checkout_and_annotates_nothing(
    tmp_path,
):
    from deploy_tools import land

    held = turn.try_take(tmp_path / "turn.lock")
    assert held is not None

    def hand_over(*args, **kwargs):
        raise turn.HandOver(held.fd, "its code lags master")

    tools, calls = build_tools(Fakes(fresh_rc=0))
    tools = dataclasses.replace(tools, gh_json=hand_over)
    opts = Options(pr="999", primary=PRIMARY, arm_merge=True, await_merge=True)
    child = ["--pr", "999", "--arm-merge", "--await-merge", "--subject", "Kept"]
    assert land._land(opts, tools, None, child) == 0
    [handed] = [c for c in calls if c[0] == "fresh_landing"]
    assert handed[1][1] == child
    assert handed[2]["turn_fd"] == held.fd
    assert "turn_wait" not in _fields(handed[2]["parent"])
    assert not annotations(calls)
    assert turn.try_take(tmp_path / "turn.lock") is not None


def _states(calls) -> list[str]:
    """The state in each state record written, in order."""
    return [json.loads(args[1])["state"] for op, args, _ in calls if op == "record"]


@pytest.mark.parametrize(
    "moved",
    [
        lambda: fresh.LandFresh("its code lags master"),
        lambda: turn.HandOver(os.open(os.devnull, os.O_RDONLY), "its code lags master"),
        lambda: fresh.GradeFresh(["--pr", "999"], "its code lags master"),
    ],
    ids=["land-fresh", "hand-over", "grade-fresh"],
)
def test_a_landing_stopped_once_its_fresh_checkouts_landing_runs_records_no_ending(
    moved,
):
    """That landing records the ending, which a write here would replace."""
    from deploy_tools import land

    def leave(*args, **kwargs):
        raise moved()

    def stop() -> None:
        raise fresh.Stopped(signal.SIGTERM)

    tools, calls = build_tools(Fakes(during_fresh=stop))
    tools = dataclasses.replace(tools, gh_json=leave)
    opts = Options(pr="999", primary=PRIMARY, arm_merge=True, await_merge=True)
    with pytest.raises(fresh.Stopped):
        land._land(opts, tools, None, ["--pr", "999"])
    assert _states(calls)[-1] == "handed-off"
    assert not annotations(calls)


def test_a_grading_landing_stopped_at_its_first_read_records_that_its_pr_needs_a_rerun(
    monkeypatch,
):
    from deploy_tools import land

    def stopped(*args, **kwargs):
        raise fresh.Stopped(signal.SIGTERM)

    tools, calls = build_tools(Fakes(stale_code=["scripts/lib/render_guard.py"]))
    opts = Options(pr="999", primary=PRIMARY)
    land._land(opts, tools, None, ["--pr", "999"])
    [handed] = [c for c in calls if c[0] == "fresh_landing"]
    monkeypatch.setenv(fresh.LEDGER_ENV, handed[2]["parent"])

    tools, calls = build_tools(Fakes())
    tools = dataclasses.replace(tools, gh_json=stopped)
    with pytest.raises(fresh.Stopped):
        land._land(opts, tools, None, ["--pr", "999"])
    [ending] = [json.loads(args[1]) for op, args, _ in calls if op == "record"]
    assert (ending["verdict"], ending["next"]) == ("aborted", "rerun")


def test_a_landing_stopped_before_its_fresh_checkouts_landing_starts_records_its_ending():
    from deploy_tools import land

    def leave(*args, **kwargs):
        raise fresh.LandFresh("its code lags master")

    def stopped(*args, **kwargs):
        raise fresh.Stopped(signal.SIGTERM)

    tools, calls = build_tools(Fakes())
    tools = dataclasses.replace(tools, gh_json=leave, fresh_landing=stopped)
    opts = Options(pr="999", primary=PRIMARY, arm_merge=True, await_merge=True)
    with pytest.raises(fresh.Stopped):
        land._land(opts, tools, None, ["--pr", "999"])
    assert _states(calls)[-1] == "verdict"
    assert "verdict=aborted" in annotations(calls)[0]


# A draft that waits one poll for the turn, then takes it and merges.
_DRAFT_VIEWS = {
    "state,title,body,reviewDecision": {"state": "OPEN", "title": "T", "body": ""},
    "headRefOid": {"headRefOid": HEAD},
    "state,mergeable,headRefOid": [OPEN, MERGED],
    START_VIEW: {"isDraft": True, **OPEN},
}


def _is_merge(call) -> bool:
    name, args, _ = call
    return name == "gh" and "PUT" in args and args[3].endswith("/merge")


def _fields(line: str) -> dict[str, str]:
    """The `name=value` fields of a ledger line or a `fresh.LEDGER_ENV` value."""
    pairs = (field.partition("=") for field in line.split())
    return {name: value for name, _, value in pairs}


def test_a_landing_that_waited_for_the_turn_hands_its_wait_over_with_it(
    tmp_path, monkeypatch
):
    from deploy_tools import land

    held = turn.try_take(tmp_path / "turn.lock")
    assert held is not None
    monkeypatch.setenv(fresh.LEDGER_ENV, "elapsed=900 turn_wait=540")
    tools, calls = build_tools(Fakes(gh_views=_DRAFT_VIEWS, turn=[False, True]))
    real_gh = tools.gh

    def gh(*args, **kwargs):
        if "ready" in args:
            raise turn.HandOver(held.fd, "its code lags master")
        return real_gh(*args, **kwargs)

    tools = dataclasses.replace(tools, gh=gh)
    opts = Options(
        pr="999", primary=PRIMARY, arm_merge=True, await_merge=True, merge_poll=7
    )
    land._land(opts, tools, None, ["--pr", "999"])
    [handed] = [c for c in calls if c[0] == "fresh_landing"]
    passed = _fields(handed[2]["parent"])
    assert passed["turn_wait"] == str(540 + 7)
    assert int(passed["elapsed"]) >= 900 + 7


def test_a_merged_pr_graded_fresh_passes_on_its_elapsed_time_and_turn_wait(
    tmp_path,
):
    from deploy_tools import land

    tools, calls = build_tools(
        Fakes(gh_views=_DRAFT_VIEWS, turn=[False, True], fresh_rc=75)
    )

    def stale_after_the_merge(base):
        return ["scripts/lib/render_guard.py"] if any(map(_is_merge, calls)) else []

    tools = dataclasses.replace(tools, stale_code=stale_after_the_merge)
    opts = Options(
        pr="999", primary=PRIMARY, arm_merge=True, await_merge=True, merge_poll=7
    )
    assert land._land(opts, tools, None, ["--pr", "999"]) == 75
    [graded] = [c for c in calls if c[0] == "fresh_landing"]
    passed = _fields(graded[2]["parent"])
    assert passed["turn_wait"] == "7"
    assert int(passed["elapsed"]) >= 7


def test_a_fresh_landing_writes_its_ledger_line_from_its_parents_start_and_waits(
    land_run, monkeypatch
):
    monkeypatch.setenv(
        fresh.LEDGER_ENV, "elapsed=900 turn_wait=540 serial_wait=30 yield_wait=60"
    )
    fakes = Fakes(gh_views=_DRAFT_VIEWS)
    rc, out, _, _, logline = land_run(["--arm-merge", "--await-merge"], fakes)
    assert rc == 0, out
    fields = _fields(logline)
    assert int(fields["wait_merge"]) >= 900
    assert int(fields["total"]) >= 900
    assert (fields["turn_wait"], fields["serial_wait"], fields["yield_wait"]) == (
        "540",
        "30",
        "60",
    )
    assert fresh.LEDGER_ENV not in os.environ


def test_a_fresh_landing_counts_its_merge_budgets_and_deadline_from_its_own_start(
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


def test_a_handed_over_turn_whose_checkout_failed_ends_refused_and_frees_the_turn(
    tmp_path, capsys, verdict_record
):
    from deploy_tools import land

    held = turn.try_take(tmp_path / "turn.lock")
    assert held is not None

    def hand_over(*args, **kwargs):
        raise turn.HandOver(held.fd, "its code lags master")

    tools, calls = build_tools(Fakes(fresh_fails="git fetch: offline"))
    tools = dataclasses.replace(tools, gh_json=hand_over)
    opts = Options(pr="999", primary=PRIMARY, arm_merge=True, await_merge=True)
    assert land._land(opts, tools, None, ["--pr", "999", "--arm-merge"]) == 1
    out = capsys.readouterr().out
    assert "VERDICT: refused" in out
    assert "git fetch: offline; nothing is merged" in out
    [logline] = annotations(calls)
    assert "verdict=refused" in logline
    assert "refused" in verdict_record.read_text()
    assert turn.try_take(tmp_path / "turn.lock") is not None


def test_the_lander_unit_refuses_fresh():
    assert "--fresh" in handoff.refused_flags(Options(pr="7", fresh=True))


def test_the_lander_unit_accepts_a_landing_without_fresh():
    assert handoff.refused_flags(Options(pr="7")) == []

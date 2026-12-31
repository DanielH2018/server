"""publish_pr.py: the sequence docs-refresh runs to put its commit on a PR.

An earlier run's branch is deleted first, a PR is opened, only the run's branch is pushed, the
failure text is kept, and the local master is reset after the push.
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from deploy_tools import publish_pr
from lib.git_testing import scrubbed_env
from lib.proc_testing import fake_bin, path_with, run

from _publish_pr_fakes import TIMEOUT, Recorder, cp

SCRIPT = Path(publish_pr.__file__)
NOW = datetime(2026, 9, 4, 1, 30, tzinfo=UTC)
BRANCH = "docs-refresh/2026-09-04-0130"
_LIST = ("git", "ls-remote", "--heads", "origin", "docs-refresh/*")


def _publish(rec: Recorder) -> publish_pr.PublishOutcome:
    return publish_pr.publish(
        "docs-refresh/", "docs: refresh", "body", rec.tools(), now=NOW
    )


def test_the_happy_path_runs_the_seven_steps_in_order():
    rec = Recorder()
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_PUBLISHED
    assert out.message == f"PR opened for {BRANCH}; landing PR #42"
    assert rec.calls == [
        _LIST,
        ("git", "branch", BRANCH, "HEAD"),
        ("git", "push", "-u", "origin", BRANCH),
        ("git", "reset", "--hard", "HEAD~1"),
        ("git", "branch", "-D", BRANCH),
        (
            "gh",
            "pr",
            "create",
            "--head",
            BRANCH,
            "--title",
            "docs: refresh",
            "--body",
            "body",
        ),
        ("land", "--pr", "42", "--arm-merge", "--await-merge", "--detach"),
    ]


def test_an_earlier_runs_branches_are_deleted_before_the_push():
    """Deleting the head branch closes its PR, so one save PR is open at a time."""
    heads = (
        "9f8e7d6\trefs/heads/docs-refresh/2026-09-03-0600\n"
        "1a2b3c4\trefs/heads/claude/docs-refresh/notes\n"
    )
    rec = Recorder({"git ls-remote": cp(out=heads)})
    assert _publish(rec).rc == publish_pr.PUBLISH_PUBLISHED
    delete = ("git", "push", "origin", "--delete", "docs-refresh/2026-09-03-0600")
    assert rec.calls.index(delete) < rec.calls.index(("git", "branch", BRANCH, "HEAD"))


@pytest.mark.parametrize(
    "failure",
    [
        {"git ls-remote": cp(128, err="Could not resolve host: github.com")},
        {
            "git ls-remote": cp(out="9f8e7d6\trefs/heads/docs-refresh/old\n"),
            "git push": cp(1, err="Could not resolve host: github.com"),
        },
        {"git ls-remote": TIMEOUT},
    ],
    ids=["list-failed", "delete-failed", "origin-silent"],
)
def test_an_earlier_branch_that_cannot_be_cleared_publishes_nothing(failure):
    rec = Recorder(failure)
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_STILL_LOCAL
    assert "nothing was published" in out.message
    assert not any(c[1] in ("branch", "reset") or c[0] == "gh" for c in rec.calls)


def test_a_failed_push_leaves_the_commit_local_and_says_so():
    rec = Recorder(
        {"git push": cp(1, err="remote: declined due to repository rule violations")}
    )
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_STILL_LOCAL
    assert "commit is local on master" in out.message
    assert "repository rule violations" in out.message, "the failure text must survive"
    assert ("git", "reset", "--hard", "HEAD~1") not in rec.calls
    assert not any(c[0] == "gh" for c in rec.calls)
    # Left behind, the dead local branch fails a retry in the same UTC minute.
    assert ("git", "branch", "-D", BRANCH) in rec.calls


def test_a_failed_reset_reports_master_still_ahead_and_stops_before_the_pr():
    """A reset failure (index lock, tree dirtied between the guard and here) must not be
    swallowed: pressing on would report "PR opened ... with auto-merge" while master is
    still one commit ahead of origin, and homelab-checkout-sync refuses the checkout (reason
    `ancestry`) once the squash lands under a new SHA."""
    rec = Recorder({"git reset": cp(1, err="Unable to create '.git/index.lock'")})
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_PUSHED_NO_PR
    assert "master is still one commit ahead of origin" in out.message
    assert "index.lock" in out.message
    assert ("git", "branch", "-D", BRANCH) not in rec.calls
    assert not any(c[0] == "gh" for c in rec.calls)


def test_a_failed_pr_create_reports_the_branch_as_published():
    """Exit 2 says the branch is on origin with no PR, so nothing is left to push."""
    rec = Recorder({"gh pr create": cp(1, err="HTTP 401: Bad credentials")})
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_PUSHED_NO_PR
    assert out.message.startswith(f"{BRANCH} published but PR creation failed")
    assert "Bad credentials" in out.message
    assert ("git", "reset", "--hard", "HEAD~1") in rec.calls
    assert not any(c[0] == "land" for c in rec.calls)


def test_a_landing_that_fails_to_start_is_reported_distinctly():
    rec = Recorder({"land --pr": cp(2, err="land.py: error: bad flag")})
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_PUSHED_NO_PR
    assert out.message.startswith(
        f"PR #42 opened for {BRANCH} but its landing could not be started"
    )
    assert "bad flag" in out.message


def test_busy_landing_slots_still_report_the_pr_as_published():
    """The PR is open and CI runs on it, so a full slot set is not a failure."""
    rec = Recorder(
        {
            "land --pr": cp(
                publish_pr.LAND_GAVE_UP, err="land: 3 landings are already live"
            )
        }
    )
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_PUBLISHED
    assert out.message.startswith(f"PR #42 opened for {BRANCH}; no landing started")


def test_a_create_that_prints_no_pr_url_starts_no_landing():
    """A landing needs the number; one started on a guess could merge someone else's PR."""
    rec = Recorder({"gh pr create": cp(0, out="Warning: 1 uncommitted change\n")})
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_PUSHED_NO_PR
    assert "gh printed no PR number" in out.message
    assert not any(c[0] == "land" for c in rec.calls)


# lib.gh.gh bounds every call at 60s, so TimeoutExpired is reachable. Both calls sit after the
# push and reset, so a raise would exit 1 with a traceback.


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ("gh pr create", f"{BRANCH} published but PR creation failed"),
        (
            "land --pr",
            f"PR #42 opened for {BRANCH} but its landing could not be started",
        ),
    ],
    ids=["creating-the-pr", "starting-the-landing"],
)
def test_a_timeout_after_the_push_is_exit_2_not_a_raise(call, message):
    rec = Recorder({call: TIMEOUT})
    out = _publish(rec)
    assert out.rc == publish_pr.PUBLISH_PUSHED_NO_PR
    assert out.message.startswith(message)
    assert "timed out" in out.message
    assert ("git", "push", "-u", "origin", BRANCH) in rec.calls, (
        "the branch is on origin, which is what makes exit 2 the honest code"
    )


# Runs the script as the cron does, with stub `git` and `gh` on PATH, so argparse, the sys.path
# bootstrap and the subprocess boundary are exercised.


def _stub_body(name: str, log: Path) -> str:
    """One recording stub's script text, for `fake_bin` to write."""
    return (
        "#!/usr/bin/env bash\n"
        f'printf \'%s %s\\n\' "{name}" "$*" >> "{log}"\n'
        + (
            'case "$1 $2" in "pr create") echo "https://github.com/o/r/pull/7";; esac\n'
            if name == "gh"
            else ""
        )
        + "exit 0\n"
    )


# Runs the command after `--`, as the real one does inside its transient service.
_SYSTEMD_RUN_PASSTHROUGH = (
    '#!/usr/bin/env bash\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n'
)


def _land_stub(path: Path, log: Path) -> Path:
    """A stand-in for land.py, run with the interpreter publish_pr runs `land.py` with."""
    path.write_text(
        "import sys\n"
        f"with open({str(log)!r}, 'a') as f:\n"
        "    f.write('land.py ' + ' '.join(sys.argv[1:]) + '\\n')\n"
    )
    return path


def test_cli_publish_drives_real_processes_in_order(tmp_path):
    log = tmp_path / "calls.log"
    bin_dir = fake_bin(
        tmp_path / "bin",
        git=_stub_body("git", log),
        gh=_stub_body("gh", log),
        # CI's runner is a system unit, so the landing goes through systemd-run there.
        **{"systemd-run": _SYSTEMD_RUN_PASSTHROUGH},
    )
    # An inherited GIT_DIR from a hook or parent worktree points at a real repository, and one
    # argument is `reset --hard`.
    env = scrubbed_env()
    env["PATH"] = path_with(bin_dir, env=env)
    land = _land_stub(tmp_path / "land.py", log)
    args = ["publish", "--prefix", "t/", "--title", "T", "--body", "B"]
    proc = run(
        [sys.executable, str(SCRIPT), "--repo", str(tmp_path), *args]
        + ["--land-script", str(land)],
        env=env,
        check=False,
    )
    calls = log.read_text().splitlines()
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("PR opened for t/")
    expected = [
        "git ls-remote --heads origin t/*",
        "git branch t/",
        "git push -u origin t/",
        "git reset --hard HEAD~1",
        "git branch -D t/",
        "gh pr create --head t/",
        "land.py --pr 7 --arm-merge --await-merge --detach",
    ]
    assert len(calls) == len(expected), calls
    for call, prefix in zip(calls, expected, strict=True):
        assert call.startswith(prefix), (call, prefix)


@pytest.mark.parametrize(
    ("cgroup", "starts_with"),
    [
        ("0::/system.slice/homelab-docs-refresh.service\n", "systemd-run"),
        ("0::/user.slice/user-1000.slice/session-4.scope\n", sys.executable),
    ],
)
def test_a_cron_units_landing_starts_in_the_user_manager(tmp_path, cgroup, starts_with):
    """In a system unit, the detached landing died when the cron exited."""
    seen: list[list[str]] = []

    def fake_run(argv, **_kw):
        seen.append(argv)
        return cp(0)

    tools = publish_pr.real_tools(
        tmp_path, tmp_path / "land.py", read_cgroup=lambda: cgroup, run_process=fake_run
    )
    tools.land("--pr", "7", "--detach")
    [argv] = seen
    assert argv[0] == starts_with
    assert argv[-3:] == ["--pr", "7", "--detach"]

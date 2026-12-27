"""The dotfiles lander merges only the head it checked, and only when every check passes.

`main` is driven through `AgentTools.run`, so the argv it hands `gh`, the rebase script and
`bin/land-sync` is what these tests read. The lock is a real one, in a temporary git directory.

Run: uv run pytest hosts/components/renovate-agent/tests/test_land_dotfiles_pr.py
"""

import fcntl
import json
import threading

import agent_toolbox
import land_dotfiles_pr as lander
import pytest

HEAD, LANDED = "c" * 40, "d" * 40
REPO = "repos/DanielH2018/dotfiles"
# A group name puts an apostrophe and brackets into a real branch.
BRANCH = "renovate/python-(lockstep-land-after-the-homelab-repo's-matching-host-pin)"
TOOLS = "home/.chezmoidata/tools.toml"
SMALL = '@@ -1 +1 @@\n-uv = "0.13.9"\n+uv = "0.14.0"'
MAJOR = '@@ -1 +1 @@\n-rg = "15.2.0"\n+rg = "16.0.0"'
PR = {
    "number": 1717,
    "author": {"login": "app/renovate"},
    "isCrossRepository": False,
    "baseRefName": "main",
    "state": "OPEN",
    "headRefName": BRANCH,
    "headRefOid": HEAD,
}
MERGED = (0, json.dumps({"merged": True, "sha": LANDED}))
UNMERGED = (0, json.dumps({"merged": False}))
FAILED = (1, "HTTP 502")
CHECKOUT = "/home/ubuntu/.local/share/chezmoi"


def _files(patch):
    return [{"filename": TOOLS, "status": "modified", "patch": patch}]


def _soak(state="success", creator="renovate[bot]"):
    context = "renovate/stability-days"
    return [{"context": context, "state": state, "creator": {"login": creator}}]


def _gate(conclusion):
    status = "completed" if conclusion else "in_progress"
    return {
        "check_runs": [{"name": "gate", "status": status, "conclusion": conclusion}]
    }


def _pushes(login):
    return [
        {"activity_type": "push", "actor": {"login": login}, "after": HEAD},
        {"activity_type": "branch_creation", "actor": {"login": "renovate[bot]"}},
    ]


def _review(head=HEAD):
    return {
        "user": {"login": "DanielH2018"},
        "state": "APPROVED",
        "commit_id": head,
        "submitted_at": "2026-12-27T00:00:00Z",
    }


class _GitHub:
    """Answers every process the lander starts; the defaults describe a PR that may land."""

    def __init__(
        self,
        git_dir,
        pr=PR,
        statuses=None,
        gate="success",
        files=None,
        pusher="renovate[bot]",
        reviews=(),
        moved=(),
        merge=MERGED,
        merged_after=UNMERGED,
        sync=(0, "  main is now dddddddd\n"),
        hub=FAILED,
    ):
        self.git_dir, self.pr, self.merge = git_dir, pr, merge
        self.merged_after, self.sync, self.calls = merged_after, sync, []
        self.hub = hub
        self.lock_free_at_merge = None
        self.listings = {
            f"{REPO}/commits/{HEAD}/statuses?": (
                _soak() if statuses is None else statuses
            ),
            f"{REPO}/pulls/1717/files?": files or _files(SMALL),
            f"{REPO}/activity?": _pushes(pusher),
            f"{REPO}/pulls/1717/reviews?": list(reviews),
        }
        self.objects = {
            f"{REPO}/commits/{HEAD}/check-runs?check_name=gate": (
                gate if gate == "unreadable" else _gate(gate)
            ),
            f"{REPO}/compare/{HEAD}...main": (
                moved
                if moved == "unreadable"
                else {
                    "files": [
                        f if isinstance(f, dict) else {"filename": f} for f in moved
                    ]
                }
            ),
        }

    def _lock_is_free(self):
        with open(self.git_dir / "land.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    def __call__(self, argv, cwd=None, timeout=120, stdin_text=None):
        self.calls.append(argv)
        if argv[0] == "git" or argv[0].endswith("/bin/land-sync"):
            assert cwd == CHECKOUT, argv
        if argv[0] == "git":
            return 0, f"{self.git_dir}\n"
        if argv[:3] == ["gh", "pr", "view"]:
            return 0, json.dumps(self.pr)
        if argv[:4] == ["gh", "api", "-X", "PUT"]:
            self.lock_free_at_merge = self._lock_is_free()
            return self.merge
        if argv[:3] == ["gh", "api", "--paginate"]:
            [answer] = [v for k, v in self.listings.items() if argv[-1].startswith(k)]
            return FAILED if answer == "unreadable" else (0, json.dumps([answer]))
        if argv == ["gh", "api", f"{REPO}/pulls/1717"]:
            return self.merged_after
        if argv[:2] == ["gh", "api"]:
            [answer] = [v for k, v in self.objects.items() if argv[2].startswith(k)]
            return FAILED if answer == "unreadable" else (0, json.dumps(answer))
        if argv[0].endswith("/bin/land-sync"):
            return self.sync
        if argv[0] == "curl":
            assert argv[-1].endswith("/library/python/tags/3.15-alpine")
            return self.hub
        assert argv[0] == "uv", argv
        assert cwd == CHECKOUT, "the rebase script reads the repo from its cwd"
        return 0, ""

    def merges(self):
        return [a for a in self.calls if "PUT" in a]

    def rebuilds(self):
        return [a[-2:] for a in self.calls if a[0] == "uv"]


def _land(tmp_path, lock_wait_s=5.0, **github):
    git_dir = tmp_path / "git"
    git_dir.mkdir(exist_ok=True)
    run = _GitHub(git_dir, **github)
    rc = lander.main(
        ["land_dotfiles_pr.py", "1717"],
        agent_toolbox.AgentTools(run=run),
        str(tmp_path / "out"),
        lock_wait_s,
    )
    return rc, (tmp_path / "out" / "1717.verdict").read_text(), run


def test_a_small_update_is_merged_at_the_checked_head_and_then_synced(tmp_path):
    rc, verdict, run = _land(tmp_path)
    assert (rc, verdict) == (0, "VERDICT: settled (dotfiles#1717 landed as dddddddd)\n")
    [merge] = run.merges()
    assert f"{REPO}/pulls/1717/merge" in merge
    assert {"merge_method=squash", f"sha={HEAD}"} <= set(merge)
    assert run.lock_free_at_merge is False
    assert run.calls[-1] == [f"{CHECKOUT}/bin/land-sync"]
    [activity] = [a[-1] for a in run.calls if "/activity?" in a[-1]]
    assert "repo%27s" in activity and "%28lockstep" in activity


@pytest.mark.parametrize(
    "github, names",
    [
        ({"pr": {**PR, "author": {"login": "DanielH2018"}}}, "author"),
        ({"pr": {**PR, "baseRefName": "master"}}, "base is not main"),
        ({"pr": "not an object"}, "cannot read the PR"),
        ({"statuses": []}, "no passed renovate/stability-days"),
        ({"statuses": _soak("pending")}, "no passed renovate/stability-days"),
        ({"statuses": "unreadable"}, "cannot read"),
        ({"gate": "failure"}, "gate check failed"),
        ({"gate": None}, "gate check has not passed"),
        ({"gate": "unreadable"}, "cannot read"),
        ({"moved": "unreadable"}, "cannot read"),
        ({"files": _files(MAJOR)}, "needs DanielH2018's approval"),
        ({"pusher": "DanielH2018"}, "needs DanielH2018's approval"),
        (
            {"files": _files(MAJOR), "reviews": [_review("e" * 40)]},
            "needs DanielH2018's approval",
        ),
    ],
)
def test_each_failed_check_refuses_before_any_merge(tmp_path, github, names):
    # fact: hosts/components/renovate-agent/CLAUDE.md#Autonomous-role contract (it merges and deploys with no human in the loop)
    rc, verdict, run = _land(tmp_path, **github)
    assert rc == lander.REFUSED_EXIT
    assert verdict.startswith("REFUSED: ") and names in verdict
    assert run.merges() == [] and run.rebuilds() == []


@pytest.mark.parametrize("why", [{"files": _files(MAJOR)}, {"pusher": "DanielH2018"}])
def test_the_operators_approval_of_the_head_lands_what_needs_it(tmp_path, why):
    rc, _, run = _land(tmp_path, reviews=[_review()], **why)
    assert rc == 0 and len(run.merges()) == 1


def test_an_image_digest_lands_only_once_docker_hub_dates_it(tmp_path):
    line = "FROM python:3.15-alpine@sha256:"
    path = "home/private_dot_claude/hooks/artifact-server/Dockerfile"
    patch = f"@@ -3 +3 @@\n-{line}{'a' * 64}\n+{line}{'b' * 64}"
    files = [{"filename": path, "status": "modified", "patch": patch}]
    served = {"digest": f"sha256:{'b' * 64}", "tag_last_pushed": "2020-01-01T00:00:00Z"}
    rc, _, run = _land(tmp_path, files=files, hub=(0, json.dumps(served)))
    assert rc == 0 and len(run.merges()) == 1
    rc, verdict, run = _land(tmp_path, files=files)
    assert rc == lander.REFUSED_EXIT and "cannot be aged" in verdict
    assert run.merges() == []


def test_a_change_of_main_to_other_files_does_not_hold_the_pr(tmp_path):
    rc, _, run = _land(tmp_path, moved=["bin/land", "README.md"])
    assert rc == 0 and len(run.merges()) == 1


@pytest.mark.parametrize(
    "moved", [TOOLS, {"filename": "tools.toml", "previous_filename": TOOLS}]
)
def test_a_pr_main_has_overtaken_is_rebuilt_and_not_merged(tmp_path, moved):
    rc, verdict, run = _land(tmp_path, moved=[moved])
    assert rc == lander.REFUSED_EXIT and f"main changed {TOOLS}" in verdict
    assert run.merges() == []
    assert run.rebuilds() == [
        ["/home/ubuntu/server/scripts/dev/renovate_rebase.py", "1717"]
    ]


def test_an_approved_pr_main_has_overtaken_is_not_rebuilt(tmp_path):
    """A rebuild makes a new head, which voids the approval."""
    rc, verdict, run = _land(
        tmp_path, moved=[TOOLS], files=_files(MAJOR), reviews=[_review()]
    )
    assert rc == lander.REFUSED_EXIT and "would void" in verdict
    assert run.merges() == [] and run.rebuilds() == []


def test_a_change_of_main_too_long_to_list_refuses(tmp_path):
    moved = [f"f{n}" for n in range(lander.COMPARE_CAP)]
    rc, verdict, run = _land(tmp_path, moved=moved)
    assert rc == lander.REFUSED_EXIT and "does not list everything" in verdict
    assert run.merges() == []


def test_a_merge_github_refuses_is_a_refusal(tmp_path):
    rc, verdict, _ = _land(tmp_path, merge=(1, "HTTP 409: Head branch was modified"))
    assert rc == lander.REFUSED_EXIT and "Head branch was modified" in verdict


def test_a_merge_with_no_clear_outcome_is_no_verdict(tmp_path):
    merged = (0, json.dumps({"merged": True}))
    rc, verdict, run = _land(tmp_path, merge=FAILED, merged_after=merged)
    assert rc == 1 and verdict.startswith("VERDICT: none (")
    assert not any(a[0].endswith("land-sync") for a in run.calls)


def test_a_failed_sync_after_the_merge_says_so(tmp_path):
    rc, verdict, _ = _land(tmp_path, sync=(1, "main will not fast-forward"))
    assert rc == 0
    assert verdict.startswith(agent_toolbox.UNSYNCED) and "bin/land-sync" in verdict


@pytest.fixture
def held(tmp_path):
    """The lock as another landing holds it; closing the file releases it."""
    (tmp_path / "git").mkdir()
    with open(tmp_path / "git" / "land.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield lock


def test_a_landing_waits_for_another_one_to_finish(tmp_path, held):
    threading.Timer(0.2, held.close).start()
    rc, _, run = _land(tmp_path, lock_wait_s=30)
    assert rc == 0 and len(run.merges()) == 1


def test_a_lock_that_stays_held_refuses_before_any_read(tmp_path, held):
    rc, verdict, run = _land(tmp_path, lock_wait_s=0.2)
    assert rc == lander.REFUSED_EXIT and "another landing held the lock" in verdict
    assert not any(a[0] == "gh" for a in run.calls)

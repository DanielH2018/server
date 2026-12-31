"""land.sh refuses to land from a checkout whose landing code master has changed.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_own_checkout.py
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from _land_fakes import PRIMARY, Fakes, make_landing
from deploy_tools.land_lib import classify, fresh, own_checkout, pr_lock
from deploy_tools.land_lib.outcome import Cause, Outcome
from lib import git_testing
from lib.git_testing import commit, init_repo, scrubbed_env
from lib.proc_testing import fake_bin, path_with


def _git(*args, cwd, check):
    return git_testing.git(cwd, *args, check=check)


@pytest.fixture
def history(tmp_path: Path) -> dict[str, str]:
    """A master where `reader.py` changed after `old`, then a PR squash-merged as `merge`."""
    repo = init_repo(tmp_path / "repo")
    old = commit(repo, "old", **{"reader.py": "v1", "other.py": "v1"})
    commit(repo, "move the layout", **{"reader.py": "v2", "other.py": "v2"})
    merge = commit(repo, "the PR", **{"pr.txt": "x"})
    return {"repo": str(repo), "old": old, "merge": merge}


def _checkout(history: dict[str, str], ref: str) -> Path:
    repo = Path(history["repo"])
    git_testing.git(repo, "checkout", "-q", "--detach", ref)
    return repo


def test_a_checkout_missing_a_master_change_to_its_code_is_flagged(history):
    root = _checkout(history, history["old"])
    base = f"{history['merge']}^1"
    assert own_checkout.stale_paths(_git, root, base, ["reader.py"]) == ["reader.py"]
    # A path the landing did not load is not compared.
    assert own_checkout.stale_paths(_git, root, base, ["pr.txt"]) == []
    _checkout(history, history["merge"])
    assert own_checkout.stale_paths(_git, root, base, ["reader.py"]) == []


def test_a_branch_carrying_masters_content_under_other_commits_is_clean(history):
    """A squash merge leaves the branch without master's commit but with its content."""
    root = _checkout(history, history["old"])
    commit(root, "same change, own commit", **{"reader.py": "v2"})
    base = f"{history['merge']}^1"
    assert own_checkout.stale_paths(_git, root, base, ["reader.py"]) == []


def test_an_unreadable_base_is_unknown_rather_than_clean(history):
    root = _checkout(history, history["old"])
    assert own_checkout.stale_paths(_git, root, "0" * 40, ["reader.py"]) is None


def test_the_newest_change_is_enough_for_a_checkout_below_the_tip(history):
    """An unrelated commit on top may be red, and no sync ever stops there."""
    repo, tip = _checkout(history, history["old"]), history["merge"]
    paths = ["reader.py", "other.py"]
    needed = own_checkout.newest_change(_git, repo, tip, paths)
    assert needed == _git("rev-parse", f"{tip}^1", cwd=repo, check=True).stdout.strip()
    _checkout(history, needed)
    assert own_checkout.stale_paths(_git, repo, tip, paths) == []
    assert own_checkout.newest_change(_git, repo, tip, paths) == ""


def test_a_landing_fix_merged_after_the_pr_is_flagged(history):
    root = _checkout(history, history["merge"])
    tip = commit(root, "the landing fix", **{"reader.py": "v3"})
    _checkout(history, history["merge"])
    paths = ["reader.py", "other.py"]
    assert own_checkout.stale_paths(_git, root, f"{history['merge']}^1", paths) == []
    got = own_checkout.stale_paths(_git, root, tip, paths, after=history["merge"])
    assert got == ["reader.py"]


def test_the_prs_own_change_is_clean_after_the_merge(history):
    root = _checkout(history, f"{history['merge']}^1")
    merge = history["merge"]
    assert own_checkout.stale_paths(_git, root, merge, ["pr.txt"]) == ["pr.txt"]
    assert own_checkout.stale_paths(_git, root, merge, ["pr.txt"], after=merge) == []


@pytest.mark.parametrize(
    ("opts", "argv"),
    [
        (
            {"tags": "glance", "verdict_file": "/v"},
            {"--since": f"{'m' * 40}^1", "--tags": "glance", "--verdict-file": "/v"},
        ),
        # The merge has happened, so the grading gets neither merge flag.
        (
            {"since": "pre", "arm_merge": True, "await_merge": True},
            {"--since": "pre"},
        ),
    ],
    ids=["no-since", "a-since"],
)
def test_a_stale_checkout_after_the_merge_hands_the_grading_a_since_and_no_merge_flag(
    opts, argv
):
    ln, _ = make_landing(Fakes(stale_code=["a.py"]), ci_timeout=60, **opts)
    ln.merge_sha = "m" * 40
    with pytest.raises(fresh.GradeFresh, match=r"a\.py") as raised:
        classify.refuse_stale_code(ln)
    got = raised.value.argv
    expected = {"--pr": "999", "--ci-timeout": "60", **argv}
    assert dict(zip(got[::2], got[1::2], strict=True)) == expected


def test_a_reland_missing_a_later_landing_fix_grades_from_a_fresh_checkout():
    ln, _ = make_landing(Fakes(stale_after_merge=["scripts/lib/render_guard.py"]))
    ln.merge_sha = "m" * 40
    with pytest.raises(fresh.GradeFresh, match="render_guard") as raised:
        classify.refuse_stale_code(ln)
    argv = raised.value.argv
    assert argv[argv.index("--since") + 1] == f"{'m' * 40}^1"


def test_a_landing_that_merged_its_pr_ignores_what_master_took_next():
    """A batch holder merges its members after its own PR, and one may edit landing code."""
    ln, _ = make_landing(Fakes(stale_after_merge=["a.py"]))
    ln.merge_sha = "m" * 40
    with pytest.raises(fresh.GradeFresh):
        classify.refuse_stale_code(ln)
    ln.direct_merge_subject = "Own"
    classify.refuse_stale_code(ln)


def test_a_fresh_checkouts_grading_does_not_move_again(monkeypatch):
    ln, _ = make_landing(Fakes(stale_after_merge=["a.py"]))
    ln.merge_sha = "m" * 40
    with pytest.raises(fresh.GradeFresh):
        classify.refuse_stale_code(ln)
    monkeypatch.setenv(fresh.CHILD_ENV, "1")
    classify.refuse_stale_code(ln)


@pytest.mark.parametrize(
    ("fakes", "why"),
    [
        (Fakes(stale_code=None), "git could not compare"),
        (
            Fakes(stale_after_merge=None),
            r"could not compare .* with origin/master",
        ),
    ],
    ids=["at-the-merge", "after-the-merge"],
)
def test_a_comparison_git_could_not_make_refuses(fakes, why):
    ln, _ = make_landing(fakes)
    ln.merge_sha = "m" * 40
    with pytest.raises(Outcome, match=why):
        classify.refuse_stale_code(ln)


def test_a_stale_checkout_lets_the_fresh_landing_grade_and_record(
    land_run, verdict_record
):
    """The merged PR was refused ungraded, and the caller re-ran with `--fresh`."""
    fakes = Fakes(stale_code=["scripts/lib/render_guard.py"], fresh_rc=75)
    rc, out, err, calls, logline = land_run([], fakes)
    assert rc == 75
    assert "VERDICT:" not in out and "scripts/lib/render_guard.py" in err
    [(primary, argv)] = [c[1] for c in calls if c[0] == "fresh_landing"]
    assert primary == PRIMARY and argv[:2] == ["--pr", "999"]
    assert not {"--arm-merge", "--await-merge", "--detach", "--fresh"} & set(argv)
    assert not any(c[0] == "deploy_tags" for c in calls)
    assert not logline and not verdict_record.exists()


def test_a_hand_off_whose_checkout_failed_ends_refused_and_records_it(
    land_run, verdict_record
):
    """No child landing started, so nothing else prints or records this PR's verdict."""
    fakes = Fakes(stale_code=["a.py"], fresh_fails="git fetch: offline")
    rc, out, _, _, logline = land_run([], fakes)
    assert rc == 1 and "VERDICT: refused" in out
    assert "git fetch: offline" in out and "--fresh`" in out
    assert "verdict=refused" in logline
    assert "refused" in verdict_record.read_text()


_GIT_REPORTING_A_MASTER_CHANGE = """#!{python}
import sys
args = sys.argv[1:]
changed = "scripts/lib/inventory_lists.py"
if args and args[0] in ("log", "diff"):
    specs = args[args.index("--") + 1:] if "--" in args else []
    def covers(spec):
        spec = spec.rstrip("/")
        return spec in ("", ".", ":/") or changed == spec or changed.startswith(spec + "/")
    if not specs or any(covers(s) for s in specs):
        print(changed)
"""

_STALE_WITH_A_LAZY_MODULE_UNLOADED = """
import sys
from deploy_tools import land
from deploy_tools.land_lib import own_checkout
sys.modules.pop("lib.inventory_lists", None)
sys.modules.pop("inventory_lists", None)
print("\\n".join(own_checkout.stale_landing_code("origin/master") or []))
"""


def test_a_module_a_later_phase_imports_lazily_is_compared(tmp_path):
    """The census was `sys.modules`, so a module not yet imported was never compared."""
    bin_dir = fake_bin(
        tmp_path / "bin",
        git=_GIT_REPORTING_A_MASTER_CHANGE.format(python=sys.executable),
    )
    run = subprocess.run(
        [sys.executable, "-c", _STALE_WITH_A_LAZY_MODULE_UNLOADED],
        cwd=own_checkout.OWN_CHECKOUT,
        env={**scrubbed_env(), "PATH": path_with(bin_dir), "PYTHONPATH": "scripts"},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert "scripts/lib/inventory_lists.py" in run.stdout.split()


def _armed_open_pr() -> dict:
    return {
        "state,title,body,reviewDecision": {
            "state": "OPEN",
            "title": "Document the lander",
            "body": "",
        },
        "headRefOid": {"headRefOid": "c" * 40},
        "state,mergeable,headRefOid": [
            {"state": "OPEN", "mergeable": "MERGEABLE", "headRefOid": "c" * 40},
            {"state": "MERGED", "mergeable": "MERGEABLE", "headRefOid": "c" * 40},
        ],
    }


def _merges(calls: list) -> list:
    return [
        c for c in calls if c[0] == "gh" and any(a.endswith("/merge") for a in c[1])
    ]


def test_a_comparison_git_could_not_make_refuses_before_it_merges(land_run):
    fakes = Fakes(gh_views=_armed_open_pr(), stale_code=None)
    rc, out, _, calls, _ = land_run(["--arm-merge", "--await-merge"], fakes)
    assert rc == 1 and "VERDICT: refused" in out
    assert "git could not compare" in out
    assert not _merges(calls)


_BEFORE_MERGE = ["--arm-merge", "--await-merge", "--ci-timeout", "600"]
_STALE = "scripts/deploy_tools/land_lib/classify.py"


def test_a_stale_landing_before_the_merge_reruns_from_a_fresh_checkout(land_run):
    fakes = Fakes(stale_code=[_STALE], gh_views=_armed_open_pr(), fresh_rc=75)
    rc, out, err, calls, logline = land_run(_BEFORE_MERGE, fakes)
    [rerun] = [c for c in calls if c[0] == "fresh_landing"]
    assert rerun[1][1] == [*_BEFORE_MERGE, "--pr", "999"]
    assert rerun[2]["turn_fd"] is None
    assert "turn_wait" not in rerun[2]["parent"]
    assert rc == 75
    # The fresh checkout's landing merges, prints the verdict and writes the annotation.
    assert not _merges(calls) and "VERDICT:" not in out and logline == ""
    [said] = [line for line in err.splitlines() if "fresh checkout" in line]
    assert _STALE in said and "Nothing is merged" in said


def test_a_rerun_that_finds_master_moved_again_refuses(land_run, monkeypatch):
    monkeypatch.setenv(fresh.CHILD_ENV, "1")
    fakes = Fakes(stale_code=[_STALE], gh_views=_armed_open_pr())
    rc, out, _, calls, _ = land_run(_BEFORE_MERGE, fakes)
    assert rc == 1 and "VERDICT: refused" in out
    assert "master moved again; re-run the same land.sh command" in out
    [result] = [line for line in out.splitlines() if line.startswith("LAND-RESULT:")]
    assert "verdict=refused cause=master-moved exit=1 " in result
    assert " next=rerun " in result
    assert not _merges(calls)
    assert not [c for c in calls if c[0] == "fresh_landing"]


def test_the_pr_lock_admits_the_rerun_and_refuses_another_landing(land_run):
    seen = {}

    def during_fresh() -> None:
        seen["rerun"] = pr_lock.take("999", "daniel-box")
        # Another process's landing names no held PR.
        del os.environ[pr_lock.HELD_ENV]
        seen["other"] = pr_lock.take("999", "daniel-box")
        os.environ[pr_lock.HELD_ENV] = "999"

    fakes = Fakes(
        stale_code=[_STALE], gh_views=_armed_open_pr(), during_fresh=during_fresh
    )
    rc, *_ = land_run(_BEFORE_MERGE, fakes)
    assert rc == 0
    assert seen["rerun"] is None
    assert isinstance(seen["other"], pr_lock.Holder)
    assert seen["other"].pid == str(os.getpid())


@pytest.mark.parametrize(
    "refuse, stale, cause",
    [
        (classify.refuse_stale_code_before_merge, ["a.py"], Cause.CHECKOUT_BEHIND),
        (classify.refuse_stale_code_before_merge, None, ""),
        (classify.refuse_stale_code, ["a.py"], ""),
    ],
    ids=["before-merge", "not-compared", "after-merge"],
)
def test_only_a_lander_units_refusal_before_the_merge_asks_for_a_newer_checkout(
    refuse, stale, cause
):
    ln, _ = make_landing(Fakes(stale_code=stale), require_branch_prefix="claude/")
    ln.merge_sha = "m" * 40
    with pytest.raises(Outcome):
        refuse(ln)
    assert ln.ledger.cause == cause
    assert ln.ledger.needs == ("e" * 40 if cause else "")


@pytest.mark.parametrize("merged_here", [True, False], ids=["merging", "reland"])
def test_a_service_list_this_checkout_cannot_read_is_graded_from_a_fresh_one(
    merged_here,
):
    ln, _ = make_landing(Fakes(declared_at=None))
    ln.merge_sha = "m" * 40
    ln.direct_merge_subject = "Own" if merged_here else ""
    with pytest.raises(fresh.GradeFresh, match="service list") as raised:
        classify.classify(ln)
    argv = raised.value.argv
    assert argv[argv.index("--since") + 1] == f"{'m' * 40}^1"


def test_a_service_list_a_fresh_checkout_cannot_read_either_is_graded_there(
    monkeypatch,
):
    ln, _ = make_landing(Fakes(declared_at=None))
    ln.merge_sha = "m" * 40
    monkeypatch.setenv(fresh.CHILD_ENV, "1")
    classify.classify(ln)
    assert ln.resolved_tags == ["sonarr"]

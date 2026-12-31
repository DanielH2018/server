"""`probe.py health <tag>` run from a checkout that predates the tag's k8s role.

A worktree six hours behind master had no `k8s/roles/metallb/`, so the probe guessed a workload
named `metallb` in the default namespace and failed a healthy MetalLB. The role existed on
`origin/master`, which is what lets the probe tell "this checkout is stale" from "not a k8s tag".

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_checkout.py
"""

import sys
from pathlib import Path

import pytest

from _probe_health_fixtures import QUIET
from diagnostics.probe_lib import health, health_checkout
from lib.exit_codes import PROBE_UNREADABLE
from lib.git_testing import commit, git, init_repo, scrub_process_git_env
from lib.proc_testing import run


def test_a_role_only_on_origin_is_unreadable_not_a_failure(tmp_path, capsys):
    """Exit 75 before any kubectl read, with a line the deploy notifier cannot read as a skip."""
    code = health.run_health(
        "metallb",
        served="prod",
        roles_dir=tmp_path,
        on_origin=lambda role: role == "metallb",
    )
    captured = capsys.readouterr()
    assert code == PROBE_UNREADABLE
    assert "exists on origin/master but not in this checkout" in captured.err
    assert health_checkout.STALE_CHECKOUT in captured.err
    assert "no Deployment or DaemonSet" not in captured.out + captured.err


def test_a_tag_absent_from_origin_too_keeps_the_guess_path(tmp_path):
    """A tag no role on origin names is graded by its own name, never called stale."""
    assert (
        health_checkout.stale_checkout_reason("glances", tmp_path, lambda _r: False)
        is None
    )


def test_role_on_origin_reads_the_origin_master_tree(tmp_path):
    repo = init_repo(tmp_path / "repo")
    roles_dir = repo / "k8s" / "roles"
    assert not health_checkout.role_on_origin("metallb", roles_dir, repo)  # no ref yet
    sha = commit(repo, "add role", **{"k8s/roles/metallb/tasks/main.yml": "---\n"})
    git(repo, "update-ref", "refs/remotes/origin/master", sha)
    assert health_checkout.role_on_origin("metallb", roles_dir, repo)
    assert not health_checkout.role_on_origin("glances", roles_dir, repo)
    # A file at the path is not a role directory.
    assert not health_checkout.role_on_origin("metallb/tasks/main.yml", roles_dir, repo)


def _behind_origin(tmp_path):
    """A checkout holding metallb at commit A, whose `origin/master` changed the role at B.

    Returns `(repo, roles_dir, a, b)` with HEAD detached at A, as a long-lived orchestrator
    worktree is locked at an old master. The role directory is present here, so a check that
    reads only whether it exists cannot see that origin/master has moved it.
    """
    repo = init_repo(tmp_path / "repo")
    prefix = "k8s/roles/metallb"
    a = commit(repo, "add role", **{f"{prefix}/tasks/main.yml": "---\n"})
    b = commit(
        repo,
        "change role",
        **{f"{prefix}/files/upstream/app.yaml": "kind: Deployment\n"},
    )
    git(repo, "update-ref", "refs/remotes/origin/master", b)
    git(repo, "checkout", "-q", "--detach", a)
    return repo, repo / "k8s" / "roles", a, b


def test_a_role_origin_master_changed_after_this_checkout_is_stale(
    tmp_path, monkeypatch
):
    """A checkout behind origin/master on the role's files cannot judge it.

    A role that exists here but changed on origin/master since is stale: the gate reads the old
    role definition. The git read must find
    the repository from `roles_dir`, which is how a test hands it a fixture tree.
    """
    scrub_process_git_env(monkeypatch)
    repo, roles_dir, _a, b = _behind_origin(tmp_path)
    reason = health_checkout.stale_checkout_reason(
        "metallb", roles_dir, lambda _r: True
    )
    assert reason is not None
    assert "origin/master" in reason
    # The land gate words its deferral from this marker.
    assert reason.startswith(health_checkout.STALE_CHECKOUT)

    # At the merged SHA, or past it with the checkout's own commit, the checkout can judge.
    git(repo, "checkout", "-q", "--detach", b)
    assert (
        health_checkout.stale_checkout_reason("metallb", roles_dir, lambda _r: True)
        is None
    )
    commit(repo, "local edit", **{"k8s/roles/metallb/tasks/main.yml": "--- \n"})
    assert (
        health_checkout.stale_checkout_reason("metallb", roles_dir, lambda _r: True)
        is None
    )


def test_health_from_a_checkout_behind_the_roles_merge_is_unreadable(capsys):
    """No verdict from a stale role definition, though the role is here and resolves (#5912)."""
    code = health.run_health(
        "media-volume",
        served="prod",
        prom=QUIET,
        stale_reason=lambda *_: "behind origin/master",
    )
    assert code == PROBE_UNREADABLE
    assert "media-volume: behind origin/master" in capsys.readouterr().err


def test_a_squash_merged_branch_holding_origins_role_is_not_stale(
    tmp_path, monkeypatch
):
    """A regression guard for the content exemption: a squash-merged branch is not stale.

    `origin/master` carries the role change as a commit the branch never had, yet the role's
    files match. Refusing it would fail the post-merge gate for exactly the roles the PR changed.
    It passes on a check that refuses no role it holds, and fails when the stale
    check drops the `git diff` half; `..._changed_after_this_checkout_is_stale` is the refusal.
    """
    scrub_process_git_env(monkeypatch)
    repo, roles_dir, a, _b = _behind_origin(tmp_path)
    upstream = {"k8s/roles/metallb/files/upstream/app.yaml": "kind: DaemonSet\n"}
    git(repo, "checkout", "-q", "--detach", a)
    squash = commit(repo, "squash of the branch", **upstream)
    git(repo, "update-ref", "refs/remotes/origin/master", squash)
    git(repo, "checkout", "-q", "--detach", a)
    commit(repo, "branch commit", **upstream)
    assert (
        health_checkout.stale_checkout_reason("metallb", roles_dir, lambda _r: True)
        is None
    )


_ROLE = "k8s/roles/metallb/defaults/main.yml"
# Stands for the probe: it names the tree its code and its library come from.
_PROBE = "import sys, which_tree; print(__file__, which_tree.NAME, *sys.argv[1:])\n"


@pytest.fixture
def trees(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """(primary, worktree): a session's worktree whose `origin/master` changed a role since."""
    scrub_process_git_env(monkeypatch)
    primary = init_repo(tmp_path / "primary")
    probe = "scripts/diagnostics/probe.py"
    library = "scripts/diagnostics/which_tree.py"
    old = {probe: _PROBE, library: "NAME = 'old'\n", _ROLE: "replicas: 1\n"}
    commit(primary, "first", **old)
    worktree = tmp_path / "wt"
    git(primary, "worktree", "add", "-q", "-b", "session", str(worktree))
    new = commit(primary, "role", **{library: "NAME = 'new'\n", _ROLE: "replicas: 2\n"})
    git(primary, "update-ref", "refs/remotes/origin/master", new)
    (primary / ".venv/bin").mkdir(parents=True)
    (primary / ".venv/bin/python").symlink_to(sys.executable)
    return primary, worktree


def test_a_check_from_a_worktree_behind_master_runs_the_primarys_code(
    trees, monkeypatch
):
    primary, worktree = trees
    monkeypatch.setenv("PYTHONPATH", str(worktree / "scripts/diagnostics"))
    monkeypatch.setenv("VIRTUAL_ENV", str(worktree / ".venv"))
    found = health_checkout.primary_run("metallb", worktree, primary)
    assert found is not None
    assert _ROLE in found.stale
    answer = run(found.argv, cwd=found.cwd, env=found.env, check=True).stdout
    assert answer == f"{primary}/scripts/diagnostics/probe.py new health metallb\n"
    assert not {"PYTHONPATH", "VIRTUAL_ENV"} & found.env.keys()


def test_a_check_stays_where_its_files_are_masters_or_a_landing_put_it(trees):
    primary, worktree = trees
    # The branch holds master's files without its commit, as after a squash merge.
    git(worktree, "checkout", "-q", "origin/master", "--", ".")
    git(worktree, "commit", "-qm", "the same change")
    assert health_checkout.primary_run("metallb", worktree, primary) is None

    # A landing's snapshot is detached at the commit it deployed.
    git(worktree, "checkout", "-q", "--detach", "HEAD~1")
    assert health_checkout.primary_run("metallb", worktree, primary) is None

    git(primary, "reset", "-q", "--hard", "HEAD~1")
    assert health_checkout.primary_run("metallb", primary, primary) is None

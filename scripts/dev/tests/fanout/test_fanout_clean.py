"""clean removes only a done batch whose PR merged, by lib.worktrees' content check — spec §4.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_clean.py
"""

import argparse
import dataclasses
import json
import shutil
import sys
from pathlib import Path

import pytest

from dev.fanout_lib import clean as clean_mod
from dev.fanout_lib.account import OWN
from dev.fanout_lib.clean import (
    PARKED_KEPT,
    clean_one,
    cmd_clean_one,
    remote_clean_command,
)
from dev.fanout_lib.manifest import (
    Batch,
    Manifest,
    path as manifest_path,
    save,
)
from dev.fanout_lib.target import Target, resolve
from dev.fanout_lib.transport import Tools
from dev.fanout_lib.place import main
from lib.git_testing import commit, git, init_repo, scrubbed_env
from lib.proc_testing import fake_bin, path_with, run
from lib.worktree_testing import ignore_foreign_slice_holds_env
from lib.worktrees import Worktree
from _fanout_fakes import as_operator, fake_tools

B = Batch(
    "b",
    "daniel-server",
    "/home/ubuntu/server/.claude/worktrees/fanout-b",
    "worktree-fanout-b",
    "fanout-b",
    [1],
    "t",
)


def _tree(path: Path, lock_reason: str = "") -> Worktree:
    """A registered tree at `path`, which holds the `.git` file that marks a checkout."""
    (path / ".git").write_text("gitdir: elsewhere\n")
    return Worktree(str(path), "abc", B.branch, bool(lock_reason), lock_reason)


def test_a_removed_tree_whose_branch_refuses_to_delete_is_reported_as_kept(tmp_path):
    state, why = clean_one(
        "/r",
        _tree(tmp_path),
        ask=lambda *a, **k: True,
        dirty=lambda p: False,
        remover=lambda r, t: (True, ""),
        brancher=lambda repo, branch: (False, "error: branch is checked out"),
    )
    assert state == "kept"
    assert f"branch {B.branch} not deleted: error: branch is checked out" in why


@pytest.mark.parametrize(
    ("merged", "verdict"), [(False, ("kept", PARKED_KEPT)), (True, ("removed", ""))]
)
def test_a_parked_batch_is_kept_until_its_pr_has_merged(tmp_path, merged, verdict):
    """Its claims expire with the worktree, while the open PR still holds the edits."""
    (tmp_path / ".fanout").mkdir()
    report = {"type": "result", "result": "parked: refused before merge (a hold)\nPR"}
    (tmp_path / ".fanout" / "report.json").write_text(json.dumps(report) + "\n")
    got = clean_one(
        "/r",
        _tree(tmp_path),
        ask=lambda *a, **k: merged,
        dirty=lambda p: False,
        remover=lambda r, t: (True, ""),
        brancher=lambda r, b: (True, ""),
    )
    assert got == verdict


def test_the_lock_is_released_only_for_a_tree_about_to_be_removed(tmp_path):
    tree = _tree(tmp_path, lock_reason="fanout-b")
    calls = []

    def unlocker(repo, path):
        calls.append(("unlock", path))

    def locker(repo, path, reason):
        calls.append(("lock", path, reason))

    # Red proof: an unmerged tree is kept without the lock ever being touched.
    state, why = clean_one(
        "/r",
        tree,
        ask=lambda *a, **k: False,
        dirty=lambda p: False,
        remover=lambda r, t: (True, ""),
        unlocker=unlocker,
        locker=locker,
    )
    assert state == "kept" and "not merged" in why
    assert calls == []

    # A removable tree unlocks before remove, and stays unlocked once removed.
    state, why = clean_one(
        "/r",
        tree,
        ask=lambda *a, **k: True,
        dirty=lambda p: False,
        remover=lambda r, t: (calls.append(("remove", t.path, t.locked)), (True, ""))[
            1
        ],
        unlocker=unlocker,
        locker=locker,
        brancher=lambda r, b: (True, ""),
    )
    assert state == "removed"
    assert calls == [("unlock", tree.path), ("remove", tree.path, False)]

    # Red proof: a removal that fails puts the lock back with its original reason.
    calls.clear()
    state, why = clean_one(
        "/r",
        tree,
        ask=lambda *a, **k: True,
        dirty=lambda p: False,
        remover=lambda r, t: (False, "disk full"),
        unlocker=unlocker,
        locker=locker,
    )
    assert state == "kept" and "disk full" in why
    assert calls == [("unlock", tree.path), ("lock", tree.path, "fanout-b")]


STALE_SCRIPT = (
    'import sys\nprint("kept:", sys.argv[-2], "judged by a stale fanout.py")\n'
)
SCRIPTS = Path(clean_mod.__file__).resolve().parents[2]


def _scratch_with_a_stale_primary(tmp_path):
    """A primary checkout behind `origin/master`, and a locked batch worktree cut from it.

    `origin/master` holds this suite's `scripts/`. The primary's work tree and the batch
    worktree both hold the commit before it, whose `fanout.py` keeps every tree. The batch
    branch holds a change master lacks, so no local layer of `is_merged` calls it landed.
    """
    origin = init_repo(tmp_path / "origin.git", bare=True)
    primary = init_repo(tmp_path / "primary")
    git(primary, "remote", "add", "origin", str(origin))
    commit(primary, "stale", **{"scripts/dev/fanout.py": STALE_SCRIPT})
    worktree = tmp_path / "w"
    git(primary, "worktree", "add", "-q", "-b", B.branch, str(worktree))
    commit(worktree, "work", **{"feature.txt": "unlanded\n"})
    git(primary, "worktree", "lock", "--reason", B.unit, str(worktree))
    shutil.rmtree(primary / "scripts")
    shutil.copytree(
        SCRIPTS,
        primary / "scripts",
        ignore=shutil.ignore_patterns("__pycache__", "tests", "*.json"),
    )
    commit(primary, "current")
    git(primary, "push", "-q", "origin", "master")
    git(primary, "reset", "-q", "--hard", "HEAD~1")
    return primary, worktree


def _clean_for_real(tmp_path, primary, worktree, gh):
    """Run `place clean` over one batch, executing the chain it builds under bash.

    `gh` is the stub forge. `uv` drops its flags and runs this suite's interpreter, and
    `systemctl` reports the unit inactive. The slice rule is off in that bash's `clean-one`;
    see `lib.worktree_testing`.

    Returns:
        `(manifest, exit status)`.
    """
    stub_bin = fake_bin(
        tmp_path / "bin",
        systemctl='#!/bin/sh\ncase "$2" in is-active) exit 3 ;; esac\nexit 0\n',
        gh=gh,
        uv=(
            '#!/bin/sh\nwhile [ "$1" != python ]; do shift; done; shift\n'
            f'exec {sys.executable} "$@"\n'
        ),
    )
    (tmp_path / "tmp").mkdir()
    env = scrubbed_env(
        TMPDIR=str(tmp_path / "tmp"), **ignore_foreign_slice_holds_env(tmp_path)
    )
    env["PATH"] = path_with(stub_bin, env=env)

    def run_here(_host, command, timeout, stdin=None):
        command = command.replace(OWN.checkout, str(primary))
        assert OWN.checkout not in command  # never aimed at the shared checkout
        return run(["bash", "-c", command], env=env, timeout=timeout)

    batch = dataclasses.replace(B, worktree=str(worktree))
    manifest = _manifest(tmp_path / "runs", [batch])
    tools = dataclasses.replace(fake_tools()[0], run=run_here)
    code = main(
        ["clean", manifest.run_id, "--manifest-root", str(tmp_path / "runs")], tools
    )
    return manifest, code


def test_a_landed_batch_is_removed_by_masters_clean_one_though_the_primary_checkout_is_stale(
    tmp_path, capsys
):
    """daniel-server's case: no job fast-forwards its primary checkout.

    `gh` answers a merged head that is not the local tip and a compare of `ahead`, which is a
    squash-merged batch `land.sh` merged master into.
    """
    primary, worktree = _scratch_with_a_stale_primary(tmp_path)
    gh = f'#!/bin/sh\ncase "$1" in\n  pr) echo {"f" * 40} ;;\n  api) echo ahead ;;\nesac\n'

    manifest, code = _clean_for_real(tmp_path, primary, worktree, gh)

    out = capsys.readouterr().out
    assert code == 0, out
    assert f"b on daniel-server: removed: {worktree}" in out
    assert not worktree.exists()
    assert B.branch not in git(primary, "branch", "--list").stdout
    assert not manifest_path(manifest.run_id, tmp_path / "runs").exists()
    assert list((tmp_path / "tmp").iterdir()) == []


def test_an_unmerged_batch_is_kept_by_masters_clean_one(tmp_path, capsys):
    primary, worktree = _scratch_with_a_stale_primary(tmp_path)

    manifest, code = _clean_for_real(tmp_path, primary, worktree, "#!/bin/sh\n")

    out = capsys.readouterr().out
    assert code == 0, out
    assert f"b on daniel-server: kept: {worktree} {B.branch} not merged" in out
    assert (worktree / "feature.txt").exists()
    assert B.branch in git(primary, "branch", "--list").stdout
    assert manifest_path(manifest.run_id, tmp_path / "runs").exists()


def _porcelain(path: str) -> str:
    return f"worktree {path}\nHEAD abc\nbranch refs/heads/{B.branch}\n\n"


def test_cmd_clean_one_default_ask_merges_into_the_targets_base():
    seen = {}

    def fake_clean_one(checkout, tree, *, ask, **_):
        seen["base"] = ask.keywords["base"]
        return "kept", "(fake)"

    args = argparse.Namespace(
        worktree=B.worktree, branch=B.branch, repo="DanielH2018/server", discard=False
    )
    code = cmd_clean_one(
        args,
        Tools(),
        list_worktrees=lambda: _porcelain(B.worktree),
        clean=fake_clean_one,
    )
    assert code == 0
    assert seen["base"] == resolve("DanielH2018/server").base


def test_cmd_clean_one_matches_a_symlinked_path_spelling(tmp_path, capsys):
    real = tmp_path / "real"
    real.mkdir()
    (real / ".git").write_text("gitdir: elsewhere\n")
    link = tmp_path / "link"
    link.symlink_to(real)
    args = argparse.Namespace(
        worktree=str(link), branch=B.branch, repo="DanielH2018/server", discard=False
    )
    code = cmd_clean_one(
        args,
        Tools(),
        list_worktrees=lambda: _porcelain(str(real)),
        ask=lambda *a, **k: False,
        dirty=lambda p: False,
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "already gone" not in out
    assert "kept:" in out


def test_cmd_clean_one_judges_an_unregistered_tree_by_the_batchs_branch(
    tmp_path, capsys
):
    """An unregistered path read as removed retired the run while its branch still held work."""
    primary, worktree = _scratch_with_a_stale_primary(tmp_path)
    git(primary, "worktree", "unlock", str(worktree))
    git(primary, "worktree", "remove", str(worktree))
    args = argparse.Namespace(
        worktree=str(worktree),
        branch=B.branch,
        repo="DanielH2018/server",
        discard=False,
    )

    def clean(_checkout, tree, **seams):
        return clean_one(str(primary), tree, **seams)

    cmd_clean_one(
        args, Tools(), list_worktrees=lambda: "", ask=lambda *a: False, clean=clean
    )

    out = capsys.readouterr().out
    assert f"kept: {worktree} — branch {B.branch} unmerged, tree gone" in out


def _manifest(tmp_path, batches):
    manifest = Manifest("20260101T000010Z", "o", batches)
    save(manifest, root=tmp_path)
    return manifest


def test_a_dotfiles_clean_fetches_main_and_runs_this_repos_copy_with_repo():
    """Its worktree carries no copy of this script, and its default branch is `main`."""
    wt = "/home/ubuntu/.local/share/chezmoi/.claude/worktrees/fanout-763"
    dotfiles = Batch(
        "763",
        "daniel-box",
        wt,
        "worktree-fanout-763",
        "fanout-dotfiles-763",
        [763],
        "t",
        repo="DanielH2018/dotfiles",
    )
    target = Target(
        "DanielH2018/dotfiles", "/home/ubuntu/.local/share/chezmoi", "origin/main"
    )
    cmd = as_operator(remote_clean_command(dotfiles, target=target))
    assert (
        "git -C /home/ubuntu/.local/share/chezmoi fetch --quiet origin main && " in cmd
    )
    # The chain's own fetch is of dotfiles, so the leg fetches this repo's master itself.
    assert (
        "snap=$(mktemp -d) && { "
        "git -C /home/ubuntu/server fetch --quiet origin master && "
        'mkdir -p "$snap"/server && git -C /home/ubuntu/server archive ' in cmd
    )
    assert (
        "cd /home/ubuntu/.local/share/chezmoi && RUN_HOOK_PROJECT_DIR=/home/ubuntu/server "
        'PYTHONPATH="$snap"/server/scripts '
        "uv run --no-project --no-python-downloads --python 3.15.3 python "
        f'"$snap"/server/scripts/dev/fanout.py place clean-one {wt} '
        "worktree-fanout-763 --repo DanielH2018/dotfiles; " in cmd
    )
    assert f"{wt}/scripts/dev" not in cmd

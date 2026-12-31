"""Run a remote `clean` or `abandon` chain under bash, against a scratch repo and stub commands."""

import shlex
import sys
from pathlib import Path

from dev.fanout_lib.manifest import Batch
from lib.git_testing import commit, git, init_repo, scrubbed_env
from lib.proc_testing import fake_bin, path_with, run
from lib.repo_paths import REPO
from lib.worktree_testing import ignore_foreign_slice_holds_env

BRANCH = "worktree-fanout-x"
UNIT = "fanout-x"
SCRIPTS = REPO / "scripts"


def add_origin(repo: Path) -> None:
    """Give `repo` an `origin` whose master holds a `scripts/` for the chain to archive.

    The chain's `uv` stub runs this suite's own `fanout.py`, so the archived copy only has to
    exist.
    """
    origin = init_repo(repo.parent / "origin.git", bare=True)
    commit(repo, "scripts", **{"scripts/placeholder": ""})
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "master")


def stubbed_bin(tmp_path, gh_prints=None, unit_active=False):
    """A bin directory to prepend to PATH, holding the stubs this chain must not escape.

    `systemctl` is always stubbed and records its arguments to `systemctl-calls`; the chain
    resets a transient unit, which on this host would reach the real user manager. Its
    `is-active` answers `unit_active` — 0 for active, 3 for inactive, systemctl's own codes —
    and every other verb exits 0. A stub that exited 0 for everything would read every unit
    as active and send every chain down the refusal branch.

    `gh_prints=None` models a host with no `gh` — as a stub that exits 127 printing nothing,
    which is what an absent binary looks like from inside the chain's pipeline. Simply
    leaving `gh` out of the directory would not: PATH still reaches this host's REAL `gh`,
    and leakguard catches that as a live call to the forge.
    """
    bin_dir = tmp_path / "bin"
    is_active_rc = 0 if unit_active else 3
    return fake_bin(
        bin_dir,
        uv=(
            '#!/bin/sh\nwhile [ "$1" != python ]; do shift; done; shift 2\n'
            f'PYTHONPATH={SCRIPTS} exec {sys.executable} {SCRIPTS}/dev/fanout.py "$@"\n'
        ),
        systemctl=(
            f'#!/bin/sh\necho "$@" >> {bin_dir / "systemctl-calls"}\n'
            f'case "$2" in is-active) exit {is_active_rc} ;; esac\nexit 0\n'
        ),
        gh=(
            '#!/bin/sh\necho "gh: command not found" >&2\nexit 127\n'
            if gh_prints is None
            else f"#!/bin/sh\nprintf '%s' {shlex.quote(gh_prints)}\n"
        ),
    )


def execute_chain(command, repo, worktree, stub_bin):
    """Run a remote chain under bash, with `repo` as the checkout its `clean-one` acts on.

    Args:
        command: builds the chain's text from the batch in `worktree`.
    """
    batch = Batch("x", "h", str(worktree), BRANCH, UNIT, [1], "t")
    cmd = command(batch)
    # The guard that makes running this safe: never let it name the shared checkout.
    assert str(repo) in cmd and "/home/ubuntu/server" not in cmd
    scratch = stub_bin.parent / "tmp"
    scratch.mkdir(exist_ok=True)
    env = scrubbed_env(
        TMPDIR=str(scratch), **ignore_foreign_slice_holds_env(stub_bin.parent)
    )
    env["PATH"] = path_with(stub_bin, env=env)
    return run(["bash", "-c", cmd], env=env)

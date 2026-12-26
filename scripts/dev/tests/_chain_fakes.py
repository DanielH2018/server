"""Run a remote `clean` or `abandon` chain under bash, against a scratch repo and stub commands."""

import shlex
from functools import partial
from unittest import mock

from dev.fanout_lib.clean import live_process_scan
from dev.fanout_lib.manifest import Batch
from lib.git_testing import scrubbed_env
from lib.proc_testing import fake_bin, path_with, run

BRANCH = "worktree-fanout-x"
UNIT = "fanout-x"


def stubbed_bin(tmp_path, gh_prints=None, unit_active=False, gh_script=None):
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
        systemctl=(
            f'#!/bin/sh\necho "$@" >> {bin_dir / "systemctl-calls"}\n'
            f'case "$2" in is-active) exit {is_active_rc} ;; esac\nexit 0\n'
        ),
        gh=(
            gh_script
            if gh_script is not None
            else '#!/bin/sh\necho "gh: command not found" >&2\nexit 127\n'
            if gh_prints is None
            else f"#!/bin/sh\nprintf '%s' {shlex.quote(gh_prints)}\n"
        ),
    )


def execute_chain(command, module, repo, worktree, stub_bin, proc_root=None):
    """Run a remote chain under bash, its in-use scan walking `proc_root`.

    `proc_root` defaults to an empty directory, because the scan forks per pid and the host's
    process count then sets the test's cost. Only a test that needs the scan to find a live
    process passes `/proc`.

    Args:
        command: builds the chain's text from the batch in `worktree`.
        module: the module whose `live_process_scan` the chain calls.
    """
    if proc_root is None:
        proc_root = stub_bin.parent / "proc"
        proc_root.mkdir()
    batch = Batch("x", "h", str(worktree), BRANCH, UNIT, [1], "t")
    # The chain builders take no proc-root seam, so the scan they call is wrapped here.
    scan = partial(live_process_scan, proc_root=str(proc_root))
    with mock.patch.object(module, "live_process_scan", scan):
        cmd = command(batch)
    # The guard that makes running this safe: never let it name the shared checkout.
    assert str(repo) in cmd and "/home/ubuntu/server" not in cmd
    env = scrubbed_env()
    env["PATH"] = path_with(stub_bin, env=env)
    return run(["bash", "-c", cmd], env=env)

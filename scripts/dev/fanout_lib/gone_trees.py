"""Retire a sweep-stopped batch whose tree is gone and whose issues are all closed.

The clean sweep (`clean.sweep_runs`) runs no leg for a batch it has stopped, and `place runs`
prints the batch's stored `kept:` line as it was written. So a tree removed some other way
would leave its row standing for good. `retire_gone_trees` runs before each run's legs.
"""

import dataclasses
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from dev.fanout_lib import manifest as manifest_mod
from dev.fanout_lib.manifest import Batch, Manifest
from dev.fanout_lib.transport import Tools
from dev.findings_lib.issue_model import IssueState


def _issues_closed(b: Batch, tools: Tools) -> bool:
    """Whether every issue `b` worked is closed; False when one cannot be read."""
    try:
        return all(
            tools.gh_issue(n, b.repo).state is IssueState.CLOSED for n in b.issues
        )
    except subprocess.SubprocessError, KeyError, ValueError:
        return False


def retire_gone_trees(
    run: Manifest, tools: Tools, root: Path, say: Callable[[str], None]
) -> None:
    """Record as removed each stopped batch of `run` whose tree is gone and issues closed.

    The issues are read first, so a batch with an open or unreadable issue costs no host
    call. The branch is left as it is: the row goes, not the commits, and `place abandon` is
    still the way to drop those.
    """
    for i, b in enumerate(run.batches):
        if b.removed_at or not b.sweep_stopped or not _issues_closed(b, tools):
            continue
        try:
            proc = tools.run(
                b.login, f"test -e {b.worktree}/.git || echo gone", 30.0, None
            )
        except subprocess.TimeoutExpired:
            continue
        if proc.returncode != 0 or proc.stdout.strip() != "gone":
            continue
        run.batches[i] = dataclasses.replace(
            b, removed_at=datetime.now(UTC).isoformat()
        )
        manifest_mod.save(run, root=root)
        say(
            f"{b.batch} on {b.login}: its tree {b.worktree} is gone and its issues are "
            f"closed, so the sweep records it removed; branch {b.branch} is left as it is"
        )

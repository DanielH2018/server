"""The SessionStart banner's worktree section: stray entries and remote fan-out lines.

The package name is `hooklib`, not `lib`, so it never shares a namespace-package name with
`scripts/lib` (see session-health.py's own import comment).
"""

import json
import os
import socket
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from _hook_common import primary_checkout

if TYPE_CHECKING:
    from lib.json_types import JsonValue

FANOUT_LIVE_FOR = timedelta(hours=24)


def fanout_manifest_dir() -> Path:
    """Where fanout.py place writes its run manifests.

    A function, not a module constant: `Path.home()` raises `RuntimeError` when there is no
    `HOME` and no passwd entry for the uid, and at module scope that fires during the
    hook's `from hooklib.worktree_lines import ...`, which `except ImportError` does not
    catch. The whole banner then dies on a traceback over a directory it may never read.
    Resolved here instead, the raise happens inside the fan-out probe, where
    `hooklib.sections.run_sections` catches it and every other section still prints.
    """
    return Path.home() / ".claude" / "fanout"


def _remote_host(batch: dict[str, JsonValue], me: str) -> str | None:
    """The host `batch` runs on, or None if it's on this host, cleaned, or malformed.

    Narrow except, on its own: a batch missing `host`/`branch`/`issues`, or with a
    non-list `issues`, is skipped without touching its siblings in the same manifest.

    A batch carrying `removed_at` is skipped too: `clean` took its worktree, so counting it
    would advertise a directory that no longer exists on the other host, in every session
    until the last batch of the run is cleaned. An older manifest has no such key and every
    batch reads as live, which is what it was.
    """
    try:
        if batch.get("host") == me or batch.get("removed_at"):
            return None
        if not isinstance(batch["issues"], list) or not batch["branch"]:
            return None
        host = batch["host"]
        return host if isinstance(host, str) else None
    except KeyError, AttributeError, TypeError:
        return None


def _launched_before(batch: dict[str, JsonValue], cutoff: datetime) -> bool:
    """Whether `batch` launched before `cutoff`; False when `launched_at` is absent or bad.

    An unreadable launch time reads as recent, so a batch is named in full rather than
    folded into a count on a guess.
    """
    try:
        launched_at = batch["launched_at"]
        if not isinstance(launched_at, str):
            return False
        return datetime.fromisoformat(launched_at) < cutoff
    except KeyError, TypeError, ValueError:
        return False


def remote_fanout_lines(
    manifest_dir: Path | None = None,
    local_host: str | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Fan-out worktrees on the OTHER host: git worktree list here cannot see them.

    Reads the run manifests `fanout.py place` writes under ~/.claude/fanout/ instead of
    git metadata. Isolation is two levels deep: a manifest that fails to read, parse, or
    match the expected schema is skipped on its own, and within a manifest that parses, a
    malformed batch is skipped on its own -- neither discards lines already found
    elsewhere.

    Args:
        manifest_dir: run-manifest directory (a test passes `tmp_path`). Defaults to
            `fanout_manifest_dir()`, resolved here rather than at import — see that
            function on why the default cannot be a module constant.
        local_host: this host's name (a test passes a fixed value).
        now: the current time, aware (a test passes a fixed value).

    Returns:
        Ready-to-print banner lines, or [] on any read/parse error, or with no batches
        on another host. Each run gets one line counting its batches on each host, since
        `place status <run-id>` lists them. A batch launched more than `FANOUT_LIVE_FOR`
        ago is counted on one closing line per host instead.
    """
    if manifest_dir is None:
        manifest_dir = fanout_manifest_dir()
    me = local_host or socket.gethostname()
    cutoff = (now or datetime.now(UTC)) - FANOUT_LIVE_FOR
    live = Counter()
    uncleaned = Counter()
    for path in sorted(manifest_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text())
            run_id = data["run_id"]
            batches = data.get("batches", [])
        except OSError, ValueError, KeyError, AttributeError, TypeError:
            continue
        if not isinstance(batches, list):
            continue
        for batch in batches:
            host = _remote_host(batch, me)
            if not host:
                continue
            if _launched_before(batch, cutoff):
                uncleaned[host] += 1
            else:
                live[host, run_id] += 1
    found = [
        f"  • {host}: {n} batch{'es' if n != 1 else ''} in run {run_id}"
        for (host, run_id), n in live.items()
    ]
    found += [
        f"  • {host}: {n} uncleaned from runs over a day old "
        "(fanout.py place runs; place clean <run-id> removes the merged ones)"
        for host, n in sorted(uncleaned.items())
    ]
    if not found:
        return []
    return [
        "fan-out worktrees on other hosts "
        "(uv run python scripts/dev/fanout.py place status <run-id>):",
        *found,
    ]


def stray_entry_lines(cwd: str) -> list[str]:
    """One banner line naming the entries under `<primary>/.claude/worktrees/` that are not trees.

    The dotfiles worktree pruner removes directories only, so a file a session leaves there stays until someone
    lists the directory by hand. A symlink counts as stray, even one to a directory. `cwd` is
    any checkout of the repo. With no primary checkout to name, or no such directory, the
    answer is empty.
    """
    primary = primary_checkout(cwd)
    if primary is None:
        return []
    root = Path(primary) / ".claude" / "worktrees"
    try:
        with os.scandir(root) as entries:
            stray = sorted(
                e.name for e in entries if not e.is_dir(follow_symlinks=False)
            )
    except FileNotFoundError:
        return []
    if not stray:
        return []
    noun = "entry" if len(stray) == 1 else "entries"
    return [
        f"  ⚠ {root} holds {len(stray)} non-worktree {noun}, which the pruner never "
        f"removes because it removes directories only: {', '.join(stray)}"
    ]

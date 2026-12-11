#!/usr/bin/env python3
# gen-hooks: library
#   reason: imported by block-footguns.py for its tenth rule
"""The `block-footguns` rule that keeps a git worktree off a tmpfs.

`/tmp` is a tmpfs on daniel-box and daniel-server, so every file under it is shared memory
that `MemAvailable` does not count. A worktree of this repo is about 76 MiB of checkout, and
the first `uv run` in it builds a 600 MiB `.venv`. uv hardlinks from its cache only within one
filesystem, and the cache is on disk, so the venv is a full copy held in RAM. The fleet's swap
share is usually full, so those pages cannot leave RAM either. Eight scratchpad worktrees
held daniel-box under its 8 GiB floor for 35 minutes on 2026-12-10.

The rule denies `git worktree add` when the new worktree's path lies on a tmpfs, read from the
host's mount table. It resolves the path against `-C` and the stage's directory, and it expands
`~` and each `$NAME` the command assigned earlier or the hook's environment holds. A path that
still starts with an unknown variable cannot be placed, so the rule lets it through.

It lives beside `block-footguns.py` rather than in it to keep that file under the module
length cap.
"""

import itertools
import os
import re
from collections.abc import Mapping
from pathlib import Path

from _hook_common import git_invocation

_MOUNTS = Path("/proc/self/mounts")
# `git worktree add` options that take a separate value, so the value is not the path.
_VALUED_OPTIONS = frozenset({"-b", "-B", "--reason"})
_VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def assignment(words: list[str]) -> tuple[str, str] | None:
    """The `(name, value)` a stage like `S=/tmp/x` or `export S=/tmp/x` assigns, or None."""
    if words[:1] == ["export"]:
        words = words[1:]
    if len(words) != 1:
        return None
    name, sep, value = words[0].partition("=")
    return (name, value) if sep and name.isidentifier() else None


def _expand(word: str, assigned: Mapping[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        return assigned.get(name, os.environ.get(name, match.group(0)))

    return os.path.expanduser(_VARIABLE.sub(value, word))


def _worktree_path(args: tuple[str, ...]) -> str | None:
    """The `<path>` operand of `git worktree add`'s arguments, or None."""
    if args[:1] != ("add",):
        return None
    rest = iter(args[1:])
    for word in rest:
        if word in _VALUED_OPTIONS:
            next(rest, None)
        elif word == "--":
            return next(rest, None)
        elif not word.startswith("-"):
            return word
    return None


def tmpfs_mount(path: Path, mounts: str) -> str | None:
    """The tmpfs mount point `path` lies on, or None when its filesystem is not a tmpfs.

    Args:
        path: An absolute, normalised path. It need not exist yet.
        mounts: The text of a `/proc/<pid>/mounts` table.
    """
    best, best_type = "", ""
    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        point = fields[1].replace("\\040", " ")
        inside = path == Path(point) or Path(point) in path.parents
        if inside and len(point) > len(best):
            best, best_type = point, fields[2]
    return best if best_type == "tmpfs" else None


def tmpfs_worktree_problem(
    words: list[str], here: Path, assigned: Mapping[str, str], mounts: Path = _MOUNTS
) -> str | None:
    """A `git worktree add` whose new worktree would sit on a tmpfs, or None.

    Args:
        words: The stage's words, shell keywords stripped.
        here: The directory the stage runs in, after any `cd` earlier in the command.
        assigned: The variables the command assigned before this stage.
        mounts: The mount table to read. An unreadable table lets the command through.
    """
    call = git_invocation(words)
    if call is None or call.sub != "worktree":
        return None
    operand = _worktree_path(call.args)
    if operand is None:
        return None
    raw = _expand(operand, assigned)
    if raw.startswith("$"):
        return None
    base = here
    opts = call.global_opts
    for flag, value in itertools.pairwise(opts):
        if flag == "-C":
            base = base / _expand(value, assigned)
    path = Path(os.path.normpath(base / raw))
    try:
        table = mounts.read_text(encoding="utf-8")
    except OSError:
        return None
    mount = tmpfs_mount(path, table)
    if mount is None:
        return None
    return (
        f"{path} is on the {mount} tmpfs, so the worktree is held in RAM that MemAvailable "
        "does not count. With the 600 MiB `.venv` that its first `uv run` copies in, each "
        "worktree of this repo costs about 0.65 GiB. Eight of them held daniel-box under its "
        "8 GiB floor on 2026-12-10. Put a scratch worktree under `/var/tmp/` instead: it "
        "is on disk with uv's cache, so uv hardlinks the venv rather than copying it."
    )

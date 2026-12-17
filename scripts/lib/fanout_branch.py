"""The issue numbers a fan-out batch's branch or worktree name carries.

`dev.fanout_lib.target.branch_name` names a batch branch `worktree-fanout-<batch>`, or
`worktree-<prefix>+fanout-<batch>` for the agent user, and the batch's worktree directory is
`fanout-<batch>`. A batch id is its issue numbers joined with `-`. `dev/stale_branches.py`
reads a branch's issues to tell whether a claim still holds it, and probe's landing blockers
read a worktree's issues to name the batch it belongs to.
"""

import re

_BATCH_NAME = re.compile(r"^(?:worktree-(?:[^+]*\+)?)?fanout-(\d+(?:-\d+)*)$")


def batch_issues(name: str) -> tuple[int, ...]:
    """The issue numbers a batch's branch or worktree directory name carries, or none.

    Reads both branch shapes and the bare `fanout-<batch>` directory name.
    """
    match = _BATCH_NAME.match(name)
    return tuple(int(n) for n in match.group(1).split("-")) if match else ()

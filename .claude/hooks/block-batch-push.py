#!/usr/bin/env python3
# gen-hooks: library
#   reason: an arm of bash-pretool.py, which run-hook.sh runs through `uv run python`
"""The `bash-pretool.py` arm that keeps a fan-out batch's push and PR on the batch's own branch.

Usage: `bash-pretool.py` calls `decision(payload)` on every Bash call. Run standalone, it reads
the hook payload on stdin and prints the decision: `uv run --no-sync python
.claude/hooks/block-batch-push.py < payload.json`.

WHY. A batch's PR is reviewed and landed only when its head is the batch's own branch, the
one `fanout_lib.target.branch_name` names: `worktree-fanout-<batch>`, or
`worktree-<prefix>+fanout-<batch>` for the agent user. Batch 11914 pushed to its
orchestrator's branch and opened its PR from there, so the review phase never saw it.

THE RULE. Inside a batch's worktree (`_hook_common.batch_tree`), the arm denies:

- a `git push` whose refspec names any other destination branch, a deletion of one, or
  `--all`, `--mirror` or `--branches`;
- a `git push` with no refspec, or a `gh pr create` with no `--head`, when either would take
  its destination from somewhere other than the batch's branch: the checked-out branch is
  another one, or the branch's configured upstream (`branch.<name>.merge`) names another;
- a `gh pr create` whose `--head` names another branch.

DECIDED: a PreToolUse arm, not a git pre-push hook or the Stop hook. A pre-push hook would live
in the `.git/hooks` every worktree and the operator's checkout share, the review pipeline's
hardened runs set `core.hooksPath=/dev/null`, `--no-verify` skips it, and it never sees a
`gh pr create --head`. The Stop hook reads only the final text and makes no network call, and
it fires after the stray branch and PR already exist on GitHub.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

from _hook_common import (
    BashCall,
    Unsplittable,
    batch_tree,
    emit_pretooluse_decision,
    git_invocation,
    invokes,
    read_payload,
    split_stages,
    strip_shell_keywords,
)

GIT_TIMEOUT_S = 5
_HEADS = "refs/heads/"
# `git push` options whose value is the next word.
_PUSH_VALUES = frozenset({"--repo", "--receive-pack", "--exec", "-o", "--push-option"})
_EVERY_BRANCH = frozenset({"--all", "--mirror", "--branches"})
_DELETE = frozenset({"-d", "--delete"})


def own_branch(batch: str) -> re.Pattern[str]:
    """The names a branch of batch `batch` can carry, with or without the agent user's prefix."""
    return re.compile(rf"worktree-(?:[\w.-]+\+)?fanout-{re.escape(batch)}")


def _git(root: Path, *args: str) -> str:
    """`git -C root <args>`'s stdout, stripped; "" when git fails or prints nothing."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def implicit_destination(root: Path) -> str:
    """The branch a bare `git push` or `gh pr create` in `root` targets.

    That is the checked-out branch, or the branch its configured upstream names. "" when HEAD
    is detached or unreadable.
    """
    current = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
    if not current:
        return ""
    merge = _git(root, "config", "--get", f"branch.{current}.merge")
    return merge.removeprefix(_HEADS) if merge else current


def refspec_destinations(args: list[str], current: str) -> list[str] | None:
    """The branches a `git push <args>` writes or deletes, or None when it names no refspec.

    `HEAD` and `@` stand for `current`, the checked-out branch. A destination of `*` means the
    push names every branch, as `--all` does.
    """
    positionals: list[str] = []
    deleting = False
    expect_value = False
    for word in args:
        if expect_value:
            expect_value = False
        elif word in _PUSH_VALUES:
            expect_value = True
        elif word in _EVERY_BRANCH:
            return ["*"]
        elif word in _DELETE:
            deleting = True
        elif not word.startswith("-"):
            positionals.append(word)
    if len(positionals) < 2:
        return None
    found = []
    for spec in positionals[1:]:
        source, colon, destination = spec.lstrip("+").partition(":")
        name = destination if colon and destination else source
        if name in ("HEAD", "@") and not deleting:
            name = current
        found.append(name.removeprefix(_HEADS))
    return found


def gh_head(words: list[str]) -> str | None:
    """The branch `gh pr create`'s `--head`/`-H` names, without an `owner:` part, or None."""
    head = None
    for i, word in enumerate(words):
        if word in ("-H", "--head") and i + 1 < len(words):
            head = words[i + 1]
        elif word.startswith("--head="):
            head = word.partition("=")[2]
        elif word.startswith("-H") and len(word) > 2:
            head = word[2:]
    return head.rpartition(":")[2] if head is not None else None


def _refusal(destination: str, batch: str) -> str:
    return (
        f"This is fan-out batch {batch}, and its push and PR go only to its own branch, "
        f"`worktree-fanout-{batch}` (or `worktree-<prefix>+fanout-{batch}`). This command "
        f"targets `{destination or 'an unknown branch'}`. A PR on another branch skips the "
        "batch's review and landing. Push with `git push -u origin <your branch>` and open the "
        "PR with `gh pr create --head <your branch>`; `git branch --show-current` names it."
    )


def problem(command: str, root: Path, batch: str) -> str | None:
    """The reason `command`, run in batch `batch`'s worktree `root`, is refused, or None."""
    try:
        stages = split_stages(command)
    except Unsplittable:
        return None
    ours = own_branch(batch)
    for stage in stages:
        words = strip_shell_keywords(stage)
        if invokes(words, ("gh", "pr", "create")):
            destinations = [gh_head(words) or implicit_destination(root)]
        else:
            git = git_invocation(words)
            if git is None or git.sub != "push":
                continue
            current = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
            destinations = refspec_destinations(list(git.args), current)
            if destinations is None:
                destinations = [implicit_destination(root)]
        for destination in destinations:
            if not ours.fullmatch(destination):
                return _refusal(destination, batch)
    return None


def decision(call: BashCall) -> tuple[str, str] | None:
    """The `(decision, reason)` pair for this call, or None. The `bash-pretool.py` entry point."""
    tree = batch_tree(str(call.cwd), os.environ.get("CLAUDE_PROJECT_DIR"))
    if tree is None:
        return None
    found = problem(call.command, tree.root, tree.batch)
    return ("deny", found) if found else None


def main() -> int:
    """Read the hook payload from stdin and emit the decision `decision` returns."""
    event = read_payload()
    call = event.bash() if event else None
    verdict = decision(call) if call else None
    if verdict:
        emit_pretooluse_decision("block-batch-push", *verdict)
    return 0


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print(__doc__.strip())
        sys.exit(0)
    sys.exit(main())

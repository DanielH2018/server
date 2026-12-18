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

THE RULE. Inside a batch's worktree (`_hook_common.batch_tree`), the batch's branch is the
checked-out one, when its name is a branch name of this batch. The arm denies:

- a `git push` whose refspec names any other destination branch, a deletion of one, or
  `--all`, `--mirror` or `--branches`;
- a `git push` with no refspec, or a `gh pr create` with no `--head`, when its destination is
  not the batch's branch: another branch is checked out, or the branch's configured upstream
  (`branch.<name>.merge`) names another;
- a `gh pr create` (or `gh pr new`) whose `--head` names another branch;
- every push and PR while a branch that is not the batch's is checked out, even one naming
  the batch's branch. The refusal then names `git branch -m` as the way through.

A `--dry-run` push is allowed. Only top-level stages are read, so a push inside `bash -c` or a
`$(...)`, and a destination set through `remote.<name>.push`, are not judged; `place status`
still reports a batch whose final PR is not on its branch.

WHERE IT RUNS. In this repo's batch, as an arm of `bash-pretool.py`. Another repo's batch,
such as a dotfiles one, has no `.claude/settings.json` registering that, so
`hook_settings.batch_hook_settings` registers this arm alone through `--settings`, from the batch's
snapshot of this repo.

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
    read_payload,
    stage_argvs,
    strip_shell_keywords,
)

GIT_TIMEOUT_S = 5
# A batch in another repo runs this file from its snapshot, which ships `scripts/` beside it.
_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
_HEADS = "refs/heads/"
# `git push` options whose value is the next word.
_PUSH_VALUES = frozenset(
    {
        "--repo",
        "--receive-pack",
        "--exec",
        "-o",
        "--push-option",
        "--recurse-submodules",
    }
)
_EVERY_BRANCH = frozenset({"--all", "--mirror", "--branches"})
_DELETE = frozenset({"-d", "--delete"})
_DRY_RUN = frozenset({"-n", "--dry-run"})
# `gh pr create` options whose value is the next word, so that value is never read as a flag.
_GH_VALUES = frozenset(
    {
        "-t", "--title", "-b", "--body", "-F", "--body-file", "-B", "--base", "-l", "--label",
        "-r", "--reviewer", "-a", "--assignee", "-m", "--milestone", "-p", "--project",
        "-T", "--template", "-R", "--repo", "-H", "--head",
    }
)  # fmt: skip


def own_branch(batch: str, current: str) -> str | None:
    """`current` when it is batch `batch`'s branch, with or without the agent user's prefix."""
    pattern = rf"worktree-(?:[\w.-]+\+)?fanout-{re.escape(batch)}"
    return current if re.fullmatch(pattern, current) else None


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


def implicit_destination(root: Path, current: str) -> str:
    """The branch a bare `git push` or `gh pr create` on branch `current` in `root` targets.

    That is `current`, or the branch its configured upstream names.
    """
    merge = _git(root, "config", "--get", f"branch.{current}.merge") if current else ""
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


def pr_create_args(words: list[str]) -> list[str] | None:
    """The arguments after `gh pr create` (or its alias `gh pr new`), or None for any other stage.

    A wrapper, an assignment or a path before `gh` does not hide it.
    """
    import _claude_guard  # puts the dotfiles package on sys.path
    from claude_guard.gitargv import unwrap  # ty: ignore[import-not-found]

    found = unwrap(words, "gh")
    if found is None:
        return None
    rest = found[0][1:]
    while len(rest) > 1 and rest[0] in ("-R", "--repo"):
        rest = rest[2:]
    if rest[:1] == ["pr"] and rest[1:2] in (["create"], ["new"]):
        return rest[2:]
    return None


def gh_head(args: list[str]) -> str | None:
    """The branch `gh pr create <args>` names with `--head`/`-H`, without an `owner:` part."""
    head = None
    expect = ""
    for word in args:
        if expect:
            if expect in ("-H", "--head"):
                head = word
            expect = ""
        elif word in _GH_VALUES:
            expect = word
        elif word.startswith("--head="):
            head = word.partition("=")[2]
        elif word.startswith("-H") and len(word) > 2:
            head = word[2:]
    return head.rpartition(":")[2] if head is not None else None


def _refusal(destination: str, current: str, batch: str) -> str:
    """Why a push or PR to `destination` from checked-out branch `current` is refused."""
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    from dev.fanout_lib.target import branch_name

    own = branch_name(batch)
    opening = f"This is fan-out batch {batch}, and its push and PR go only to its own branch, `{own}`. "
    if not current:
        return (
            f"{opening}This command targets a branch this hook cannot tell, because git "
            "could not read the checked-out branch; check out the batch's branch first."
        )
    if own_branch(batch, current) is None:
        return (
            f"{opening}The checked-out branch is `{current}`, which is not this batch's, so "
            "every push and PR from it is refused, even one naming the batch's branch. "
            f"Rename it first with `git branch -m {current} {own}`, then push with "
            f"`git push -u origin {own}` and open the PR with `gh pr create --head {own}`."
        )
    return (
        f"{opening}This command targets `{destination}`. A PR on another branch skips the "
        f"batch's review and landing. Push with `git push -u origin {current}` and open the "
        f"PR with `gh pr create --head {current}`."
    )


def problem(command: str, root: Path, batch: str) -> str | None:
    """The reason `command`, run in batch `batch`'s worktree `root`, is refused, or None."""
    try:
        stages = stage_argvs(command)
    except Unsplittable:
        return None
    current = None
    for stage in stages:
        words = strip_shell_keywords(stage)
        pr_args = pr_create_args(words)
        git = git_invocation(words) if pr_args is None else None
        if pr_args is not None:
            head = gh_head(pr_args)
            named = [head] if head else None
        elif git is not None and git.sub == "push" and not _DRY_RUN & set(git.args):
            named = None
        else:
            continue
        if current is None:
            current = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
        if git is not None:
            named = refspec_destinations(list(git.args), current)
        destinations = named or [implicit_destination(root, current)]
        ours = own_branch(batch, current)
        for destination in destinations:
            if ours is None or destination != ours:
                return _refusal(destination, current, batch)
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

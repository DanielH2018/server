---
name: worktree-cleanup
description: Retire a finished Claude worktree in this repo. Use when ExitWorktree refuses to remove a worktree whose PR has already merged, when deciding whether a branch still holds unlanded work, or when sweeping merged worktrees with the worktree pruner (`~/.claude/hooks/prune-worktrees.py`). Covers the squash/rebase-merge blind spot and the lock rules.
allowed-tools: Bash, Read, Grep, Glob
---

# Retiring a worktree

## `ExitWorktree` refuses a merged worktree, and it is not wrong to

It reports `N commits on <branch>` after a squash or rebase merge. Both land the content on
master under **new SHAs**, so the tool cannot see that the work survived — the branch reads
byte-identically to one holding real unlanded work.

**Do not pass `discard_changes` to argue with it.** That flag is how you lose work that was
never landed, and from the tool's side the two cases are indistinguishable.

Ask the pruner instead. `--check` runs the same four-layer ladder `--prune` deletes by:
ancestry, patch-id, content (`git merge-tree`), then the forge's record of which head it merged.

```bash
uv run ~/.claude/hooks/prune-worktrees.py --check <branch>
```

It prints `<branch>: landed (<layer>)` and exits 0, or `<branch>: unlanded` and exits 1.
Exit 64 means the branch does not resolve. Only the forge layer settles a squash-merged branch that
master has since drifted into a conflict with, so a hand comparison of `merge-tree` SHAs reads
that branch as unlanded. Leave a landed tree for the pruner rather than removing it by hand.

## The pruner

One pruner serves every repo, and the dotfiles repo owns it. `chezmoi apply` deploys it to
`~/.claude/hooks/prune-worktrees.py`, with its library in `~/.local/share/claude-worktree`. It
reads what this repo lets it do from `.claude/prune-worktrees.json` in the primary checkout.
The package's `README.md` lists that file's keys. Run it from anywhere inside the repo:

```bash
uv run ~/.claude/hooks/prune-worktrees.py            # report
uv run ~/.claude/hooks/prune-worktrees.py --prune    # remove the merged, clean, unlocked
uv run ~/.claude/hooks/prune-worktrees.py --gc       # the object-store repair alone
```

It applies the same content check `--check` does, so it collects exactly what `ExitWorktree`
refused. This repo's policy lets a patch-id or content match remove a tree (`landed_by`). In a
repo with no policy file, only ancestry and the forge remove one. When no merged PR carries the
branch's name, the forge layer looks its tip up among merged PRs' commits, so a branch pushed
to another PR's head counts as landed.

**The weekly timer removes finished trees.** A weekly timer on daniel-box and daniel-server,
`homelab-worktree-sweep.timer`, runs `--prune`
(`hosts/components/worktree-sweep/templates/worktree-sweep.sh.j2`). It removes a tree that is
merged, clean and unlocked, then deletes its orphan session branch. It is the only automatic
remover, so leave a finished tree to it.

A tree stays while its session or any other program uses it. A prune that prints `kept <tree>: in
use by a live process` is normal, and the next weekly run tries again. End that session, and never
delete the folder by hand. `git worktree remove` refuses a locked tree.

To see what a sweep would delete, and why each kept branch stays, run `--check` with no branch:

```bash
uv run ~/.claude/hooks/prune-worktrees.py --check
```

The sweep never deletes a branch on origin. `uv run python scripts/dev/stale_branches.py` lists the
branches there that nothing holds.

**A host with no pruner, or a stale one, fails loudly.** The timer exits 127 with no launcher,
69 with no library and 78 when the deployed copy is older than `--require` names, and each
fails the unit, which pages
(`hosts/tests/repo_crons/test_worktree_sweep_cron_reports_its_exit.py::test_a_host_with_no_pruner_fails_the_run`).
The fix is `chezmoi apply` on that host, after a `git pull --ff-only` of its dotfiles checkout.

## Deleting the branch afterwards

**Try `git branch -d` first, whatever you expect it to say.** It refuses a branch not merged into
HEAD **or its upstream**, and the upstream half is what makes it look inconsistent on a
squash-merged branch.

A squash-merged branch deletes cleanly with `-d` only while the local
`refs/remotes/origin/<branch>` still carries its tip, even after GitHub deleted the remote
branch. So the window in which `-d` works closes at the next `git fetch --prune`, not at the
merge. After that only `-D` does. A refusal is information: it tells you the tracking ref is gone, not that the
work is unlanded.

**`-D` is not reliably denied by the classifier.** Treat the classifier as judging the
situation rather than the flag — don't hand the operator a chore you can finish, and don't assume
the call in advance either way.

The pruner tries `-d` first, so git arbitrates where it can, and falls back to `-D` only for a
branch its own containment ladder has already settled, and only while the branch still points
at the commit it judged. The ancestry test alone misses every rebase- and squash-landed
branch, which is most of them here. It never forces a branch no layer settled.

## The stash trap

The stash stack is **shared across every worktree** of this repo, and other
sessions push and pop concurrently. Never use a bare `git stash` / `git stash pop` while
cleaning up. Prefer a temporary WIP commit; if you must stash, push with a unique message,
capture the entry's SHA from `git stash list --format='%H %gs'`, and restore with
`git stash apply <sha>`.

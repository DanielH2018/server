---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-22 06:17 UTC
generated_sha: b7c9d6ae2
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/size.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Repo size

Tracked files and lines at the last commit before 00:00 UTC on the day in `generated_at`, and at the last commit before 00:00 UTC 30 and 90 days earlier. A proposal names its net complexity delta against these numbers. A line is one line of a tracked file as `git diff --numstat` counts it from the empty tree; a binary file counts as a file with no lines. The files the docs-refresh cron commits are not counted: `docs/reference/`, `docs/assets/generated/`, `scripts/dev/pytest_shard_runner_weights.json`, `scripts/dev/affected_tests.json`.

## Files and lines per top-level tree

| Tree | Files today | Lines today | Files 30 days earlier | Lines 30 days earlier | Files 90 days earlier | Lines 90 days earlier |
|---|---:|---:|---:|---:|---:|---:|
| `scripts/` | 1,502 | 320,631 | 1,216 | 260,044 | 455 | 109,522 |
| `k8s/` | 908 | 195,221 | 1,042 | 183,870 | 0 | 0 |
| `docs/` | 241 | 134,034 | 207 | 123,109 | 92 | 29,714 |
| `hosts/` | 1,003 | 118,166 | 894 | 108,924 | 0 | 0 |
| `tests/` | 512 | 86,686 | 460 | 83,416 | 0 | 0 |
| `.claude/` | 121 | 22,106 | 111 | 20,385 | 102 | 15,378 |
| `evals/` | 61 | 10,613 | 56 | 6,677 | 44 | 1,720 |
| `.github/` | 23 | 6,106 | 21 | 6,045 | 5 | 1,053 |
| (root files) | 15 | 5,963 | 15 | 4,890 | 19 | 4,263 |
| `secrets/` | 15 | 1,314 | 14 | 1,183 | 0 | 0 |
| `styles/` | 3 | 721 | 3 | 686 | 3 | 501 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,868 | 262,788 |
| `cluster/` | 0 | 0 | 1 | 1,063 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,027 | 0 | 0 |
| **Total** | 4,407 | 901,762 | 4,046 | 801,333 | 2,589 | 424,957 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,713 | 1,430 | 775 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 34,852 | 31,302 | 27,929 |
| Rules (`.claude/rules/*.md`) | 8 | 7 | 7 |
| Skills (`.claude/skills/*/SKILL.md`) | 14 | 15 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 20 | 18 | 14 |

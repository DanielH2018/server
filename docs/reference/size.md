---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-26 23:28 UTC
generated_sha: b8aa4d86c
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/size.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Repo Size

Tracked files and lines at the last commit before 00:00 UTC on the day in `generated_at`, and at the last commit before 00:00 UTC 30 and 90 days earlier. A proposal names its net complexity delta against these numbers. A line is one line of a tracked file as `git diff --numstat` counts it from the empty tree; a binary file counts as a file with no lines. The files the docs-refresh cron commits are not counted: `docs/reference/`, `docs/assets/generated/`.

## Files and lines per top-level tree

| Tree | Files today | Lines today | Files 30 days earlier | Lines 30 days earlier | Files 90 days earlier | Lines 90 days earlier |
|---|---:|---:|---:|---:|---:|---:|
| `scripts/` | 1,493 | 294,892 | 1,230 | 266,725 | 489 | 117,104 |
| `k8s/` | 971 | 185,030 | 1,045 | 186,210 | 0 | 0 |
| `hosts/` | 939 | 110,613 | 927 | 111,861 | 0 | 0 |
| `tests/` | 529 | 86,878 | 465 | 83,975 | 0 | 0 |
| `docs/` | 210 | 68,673 | 210 | 124,844 | 94 | 30,987 |
| `.claude/` | 115 | 21,812 | 111 | 20,458 | 88 | 14,565 |
| `.github/` | 25 | 6,229 | 21 | 6,101 | 6 | 1,130 |
| (root files) | 14 | 5,601 | 15 | 4,511 | 19 | 4,157 |
| `secrets/` | 132 | 1,921 | 14 | 1,183 | 0 | 0 |
| `evals/` | 44 | 1,384 | 56 | 7,117 | 43 | 1,541 |
| `styles/` | 3 | 721 | 3 | 683 | 3 | 501 |
| `estate/` | 2 | 227 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,660 | 268,239 |
| `inventory/` | 0 | 0 | 5 | 1,032 | 0 | 0 |
| **Total** | 4,478 | 783,996 | 4,103 | 814,714 | 2,403 | 438,242 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,722 | 1,446 | 836 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 34,532 | 31,570 | 25,662 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 7 |
| Skills (`.claude/skills/*/SKILL.md`) | 13 | 15 | 15 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 18 | 11 |

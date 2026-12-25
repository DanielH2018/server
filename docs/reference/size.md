---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-25 06:17 UTC
generated_sha: 73705e239
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/size.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Repo size

Tracked files and lines at the last commit before 00:00 UTC on the day in `generated_at`, and at the last commit before 00:00 UTC 30 and 90 days earlier. A proposal names its net complexity delta against these numbers. A line is one line of a tracked file as `git diff --numstat` counts it from the empty tree; a binary file counts as a file with no lines. The files the docs-refresh cron commits are not counted: `docs/reference/`, `docs/assets/generated/`.

## Files and lines per top-level tree

| Tree | Files today | Lines today | Files 30 days earlier | Lines 30 days earlier | Files 90 days earlier | Lines 90 days earlier |
|---|---:|---:|---:|---:|---:|---:|
| `scripts/` | 1,509 | 303,190 | 1,230 | 269,737 | 480 | 114,884 |
| `k8s/` | 987 | 193,905 | 1,043 | 185,651 | 0 | 0 |
| `hosts/` | 1,005 | 116,488 | 926 | 111,637 | 0 | 0 |
| `tests/` | 532 | 87,722 | 464 | 83,822 | 0 | 0 |
| `docs/` | 211 | 69,424 | 208 | 124,448 | 93 | 30,592 |
| `.claude/` | 119 | 22,254 | 111 | 20,443 | 91 | 13,875 |
| `.github/` | 25 | 6,312 | 21 | 6,101 | 6 | 1,130 |
| (root files) | 15 | 5,750 | 15 | 4,874 | 19 | 4,165 |
| `secrets/` | 139 | 2,095 | 14 | 1,183 | 0 | 0 |
| `evals/` | 46 | 1,414 | 56 | 7,117 | 43 | 1,541 |
| `styles/` | 3 | 721 | 3 | 686 | 3 | 501 |
| `estate/` | 2 | 232 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,646 | 265,623 |
| `cluster/` | 0 | 0 | 1 | 1,065 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,033 | 0 | 0 |
| **Total** | 4,594 | 809,522 | 4,098 | 817,811 | 2,382 | 432,329 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,753 | 1,446 | 822 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 35,450 | 31,516 | 25,123 |
| Rules (`.claude/rules/*.md`) | 8 | 7 | 7 |
| Skills (`.claude/skills/*/SKILL.md`) | 14 | 15 | 16 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 19 | 18 | 11 |

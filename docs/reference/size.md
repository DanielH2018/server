---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-24 06:17 UTC
generated_sha: acf487ed1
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
| `scripts/` | 1,488 | 299,255 | 1,230 | 269,781 | 463 | 112,328 |
| `k8s/` | 986 | 196,132 | 1,043 | 185,638 | 0 | 0 |
| `hosts/` | 994 | 114,939 | 926 | 111,637 | 0 | 0 |
| `tests/` | 525 | 86,807 | 464 | 83,804 | 0 | 0 |
| `docs/` | 210 | 68,682 | 208 | 124,448 | 93 | 30,501 |
| `.claude/` | 119 | 22,104 | 111 | 20,443 | 89 | 13,518 |
| `.github/` | 22 | 6,136 | 21 | 6,101 | 6 | 1,107 |
| (root files) | 15 | 5,856 | 15 | 4,874 | 19 | 4,131 |
| `evals/` | 46 | 1,414 | 56 | 7,117 | 43 | 1,541 |
| `secrets/` | 18 | 1,338 | 14 | 1,183 | 0 | 0 |
| `styles/` | 3 | 721 | 3 | 686 | 3 | 501 |
| `estate/` | 2 | 232 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,620 | 260,950 |
| `cluster/` | 0 | 0 | 1 | 1,063 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,033 | 0 | 0 |
| **Total** | 4,429 | 803,631 | 4,098 | 817,822 | 2,337 | 424,595 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,732 | 1,446 | 797 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 35,044 | 31,511 | 24,580 |
| Rules (`.claude/rules/*.md`) | 8 | 7 | 7 |
| Skills (`.claude/skills/*/SKILL.md`) | 14 | 15 | 16 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 19 | 18 | 11 |

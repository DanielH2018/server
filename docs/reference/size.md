---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-23 06:17 UTC
generated_sha: 0d46f39aa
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
| `scripts/` | 1,468 | 304,584 | 1,229 | 269,328 | 455 | 109,566 |
| `k8s/` | 933 | 183,916 | 1,041 | 184,692 | 0 | 0 |
| `hosts/` | 993 | 115,908 | 920 | 111,145 | 0 | 0 |
| `docs/` | 215 | 89,008 | 208 | 124,202 | 92 | 29,729 |
| `tests/` | 513 | 85,729 | 462 | 83,599 | 0 | 0 |
| `.claude/` | 119 | 21,952 | 111 | 20,441 | 102 | 15,378 |
| `.github/` | 22 | 6,013 | 21 | 6,101 | 6 | 1,070 |
| (root files) | 15 | 5,799 | 15 | 4,868 | 19 | 4,266 |
| `evals/` | 47 | 1,423 | 56 | 7,117 | 44 | 1,720 |
| `secrets/` | 15 | 1,312 | 14 | 1,183 | 0 | 0 |
| `styles/` | 3 | 721 | 3 | 686 | 3 | 501 |
| `estate/` | 2 | 233 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,871 | 263,512 |
| `cluster/` | 0 | 0 | 1 | 1,063 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,034 | 0 | 0 |
| **Total** | 4,346 | 816,613 | 4,087 | 815,473 | 2,593 | 425,760 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,694 | 1,442 | 776 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 34,753 | 31,482 | 27,968 |
| Rules (`.claude/rules/*.md`) | 8 | 7 | 7 |
| Skills (`.claude/skills/*/SKILL.md`) | 14 | 15 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 19 | 18 | 14 |

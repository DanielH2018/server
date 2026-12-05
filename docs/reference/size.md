---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-05 06:17 UTC
generated_sha: eb043f426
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
| `scripts/` | 1,390 | 302,338 | 1,198 | 279,426 | 324 | 67,610 |
| `k8s/` | 1,091 | 185,679 | 0 | 0 | 0 | 0 |
| `docs/` | 233 | 130,602 | 489 | 115,814 | 87 | 25,558 |
| `hosts/` | 987 | 117,315 | 407 | 44,458 | 0 | 0 |
| `tests/` | 499 | 86,356 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,773 | 116 | 20,974 | 81 | 10,170 |
| `evals/` | 57 | 8,648 | 53 | 5,232 | 41 | 1,462 |
| (root files) | 15 | 5,827 | 20 | 5,206 | 19 | 3,715 |
| `.github/` | 22 | 5,749 | 14 | 4,271 | 4 | 746 |
| `secrets/` | 16 | 1,262 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 711 | 3 | 674 | 3 | 415 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 2,097 | 371,782 | 1,561 | 205,656 |
| **Total** | 4,428 | 865,461 | 4,398 | 847,855 | 2,121 | 315,350 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,616 | 1,580 | 497 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,809 | 31,468 | 20,077 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 18 | 11 |

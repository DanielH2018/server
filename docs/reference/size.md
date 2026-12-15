---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-15 06:17 UTC
generated_sha: 5bcf90302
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
| `scripts/` | 1,489 | 320,376 | 1,178 | 254,715 | 382 | 90,510 |
| `k8s/` | 880 | 189,503 | 968 | 171,977 | 0 | 0 |
| `docs/` | 236 | 131,597 | 197 | 118,228 | 89 | 26,384 |
| `hosts/` | 992 | 117,684 | 816 | 103,137 | 0 | 0 |
| `tests/` | 501 | 86,973 | 475 | 81,022 | 0 | 0 |
| `.claude/` | 116 | 21,531 | 112 | 19,041 | 89 | 12,347 |
| `evals/` | 60 | 9,849 | 63 | 6,086 | 41 | 1,462 |
| `.github/` | 22 | 5,837 | 18 | 5,909 | 5 | 970 |
| (root files) | 15 | 5,833 | 15 | 4,877 | 19 | 3,906 |
| `secrets/` | 16 | 1,288 | 13 | 1,147 | 0 | 0 |
| `styles/` | 3 | 714 | 3 | 684 | 3 | 431 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,737 | 241,293 |
| `cluster/` | 0 | 0 | 1 | 1,017 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,113 | 0 | 0 |
| **Total** | 4,333 | 891,386 | 3,865 | 768,967 | 2,366 | 377,321 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,679 | 1,447 | 637 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 33,863 | 28,523 | 24,697 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 20 | 17 | 11 |

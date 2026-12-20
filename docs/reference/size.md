---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-20 06:17 UTC
generated_sha: df56b59fd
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
| `scripts/` | 1,498 | 321,002 | 1,209 | 260,327 | 427 | 103,422 |
| `k8s/` | 907 | 195,248 | 994 | 175,408 | 0 | 0 |
| `docs/` | 239 | 133,704 | 217 | 121,098 | 90 | 26,782 |
| `hosts/` | 1,000 | 118,018 | 859 | 107,980 | 0 | 0 |
| `tests/` | 507 | 86,566 | 459 | 81,874 | 0 | 0 |
| `.claude/` | 121 | 22,332 | 110 | 19,964 | 90 | 13,519 |
| `evals/` | 62 | 10,192 | 65 | 7,415 | 44 | 1,720 |
| `.github/` | 23 | 6,106 | 20 | 5,864 | 5 | 970 |
| (root files) | 15 | 5,972 | 15 | 4,901 | 19 | 4,178 |
| `secrets/` | 15 | 1,314 | 14 | 1,164 | 0 | 0 |
| `styles/` | 3 | 721 | 3 | 686 | 3 | 431 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,839 | 259,852 |
| `cluster/` | 0 | 0 | 1 | 1,049 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,105 | 0 | 0 |
| **Total** | 4,393 | 901,376 | 3,972 | 788,849 | 2,518 | 410,892 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,707 | 1,438 | 734 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 35,244 | 29,978 | 28,106 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 15 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 20 | 18 | 12 |

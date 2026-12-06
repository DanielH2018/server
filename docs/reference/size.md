---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-06 06:17 UTC
generated_sha: e3028305a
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
| `scripts/` | 1,394 | 303,164 | 1,201 | 280,175 | 334 | 71,347 |
| `k8s/` | 1,076 | 183,326 | 0 | 0 | 0 | 0 |
| `docs/` | 232 | 130,379 | 207 | 112,029 | 87 | 25,720 |
| `hosts/` | 976 | 116,834 | 413 | 45,147 | 0 | 0 |
| `tests/` | 492 | 85,463 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,781 | 114 | 20,773 | 83 | 11,029 |
| `evals/` | 57 | 8,648 | 53 | 5,244 | 41 | 1,462 |
| (root files) | 15 | 5,816 | 19 | 5,059 | 19 | 3,760 |
| `.github/` | 22 | 5,749 | 15 | 4,357 | 4 | 787 |
| `secrets/` | 16 | 1,270 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 711 | 3 | 674 | 3 | 415 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 2,096 | 372,146 | 1,599 | 215,249 |
| **Total** | 4,398 | 862,342 | 4,122 | 845,622 | 2,171 | 329,787 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,608 | 1,585 | 531 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,574 | 31,166 | 21,549 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 17 | 11 |

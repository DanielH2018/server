---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-12 16:32 UTC
generated_sha: b0313f21a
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
| `scripts/` | 1,475 | 316,934 | 1,241 | 275,587 | 382 | 90,510 |
| `k8s/` | 922 | 189,280 | 0 | 0 | 0 | 0 |
| `docs/` | 236 | 131,527 | 212 | 112,955 | 89 | 26,384 |
| `hosts/` | 992 | 117,649 | 616 | 70,609 | 0 | 0 |
| `tests/` | 500 | 86,832 | 0 | 0 | 0 | 0 |
| `.claude/` | 116 | 21,526 | 115 | 20,453 | 89 | 12,347 |
| `evals/` | 60 | 9,413 | 53 | 5,572 | 41 | 1,462 |
| `.github/` | 22 | 5,837 | 17 | 5,773 | 5 | 970 |
| (root files) | 15 | 5,833 | 19 | 5,214 | 19 | 3,906 |
| `secrets/` | 16 | 1,294 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 714 | 3 | 677 | 3 | 431 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 1,739 | 304,714 | 1,737 | 241,255 |
| `cluster/` | 0 | 0 | 1 | 1,037 | 0 | 0 |
| **Total** | 4,360 | 887,040 | 4,017 | 802,609 | 2,366 | 377,283 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,670 | 1,536 | 637 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 33,705 | 29,957 | 24,692 |
| Rules (`.claude/rules/*.md`) | 7 | 8 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 20 | 17 | 11 |

---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-03 18:17 UTC
generated_sha: 9e98a9fb7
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
| `scripts/` | 1,307 | 286,972 | 1,196 | 278,981 | 209 | 57,207 |
| `k8s/` | 1,089 | 183,125 | 0 | 0 | 0 | 0 |
| `docs/` | 218 | 127,671 | 494 | 115,213 | 85 | 24,745 |
| `hosts/` | 961 | 113,410 | 399 | 44,307 | 0 | 0 |
| `tests/` | 481 | 84,378 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,563 | 116 | 21,118 | 77 | 9,569 |
| `evals/` | 57 | 8,212 | 53 | 5,227 | 41 | 1,470 |
| `.github/` | 22 | 5,640 | 14 | 4,266 | 4 | 732 |
| (root files) | 15 | 5,559 | 20 | 5,244 | 19 | 3,649 |
| `secrets/` | 15 | 1,253 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 691 | 3 | 674 | 3 | 379 |
| `estate/` | 2 | 187 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 2,138 | 379,744 | 1,463 | 186,189 |
| **Total** | 4,283 | 837,676 | 4,434 | 854,792 | 1,902 | 283,958 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,527 | 1,599 | 401 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,600 | 31,725 | 18,981 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 17 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 18 | 9 |

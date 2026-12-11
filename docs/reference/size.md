---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-11 06:17 UTC
generated_sha: 20bf2bf4c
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
| `scripts/` | 1,427 | 310,385 | 1,233 | 274,374 | 380 | 89,628 |
| `k8s/` | 972 | 187,795 | 0 | 0 | 0 | 0 |
| `docs/` | 236 | 131,150 | 211 | 112,800 | 88 | 26,231 |
| `hosts/` | 989 | 117,495 | 616 | 70,643 | 0 | 0 |
| `tests/` | 499 | 86,700 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,830 | 114 | 20,324 | 89 | 12,328 |
| `evals/` | 57 | 9,083 | 53 | 5,572 | 41 | 1,462 |
| (root files) | 15 | 5,839 | 19 | 5,137 | 19 | 3,894 |
| `.github/` | 22 | 5,817 | 17 | 5,745 | 5 | 970 |
| `secrets/` | 16 | 1,294 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 713 | 3 | 677 | 3 | 431 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 1,735 | 304,052 | 1,731 | 240,015 |
| `cluster/` | 0 | 0 | 1 | 1,037 | 0 | 0 |
| **Total** | 4,351 | 877,302 | 4,003 | 800,379 | 2,357 | 374,977 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,641 | 1,529 | 632 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,934 | 29,941 | 24,626 |
| Rules (`.claude/rules/*.md`) | 7 | 8 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 12 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 17 | 11 |

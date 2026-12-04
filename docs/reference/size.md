---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-04 06:17 UTC
generated_sha: ad2c46b7f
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
| `scripts/` | 1,342 | 295,449 | 1,197 | 279,126 | 267 | 62,622 |
| `k8s/` | 1,083 | 182,671 | 0 | 0 | 0 | 0 |
| `docs/` | 221 | 128,465 | 494 | 115,684 | 86 | 25,220 |
| `hosts/` | 978 | 115,626 | 411 | 44,849 | 0 | 0 |
| `tests/` | 487 | 84,594 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,793 | 116 | 20,974 | 80 | 9,733 |
| `evals/` | 57 | 8,648 | 53 | 5,232 | 41 | 1,470 |
| (root files) | 15 | 5,708 | 20 | 5,249 | 19 | 3,687 |
| `.github/` | 22 | 5,682 | 14 | 4,266 | 4 | 732 |
| `secrets/` | 16 | 1,253 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 691 | 3 | 674 | 3 | 405 |
| `estate/` | 2 | 182 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 2,134 | 377,638 | 1,506 | 196,920 |
| **Total** | 4,339 | 849,777 | 4,443 | 853,710 | 2,007 | 300,807 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,567 | 1,601 | 444 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 33,289 | 31,602 | 19,285 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 17 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 18 | 11 |

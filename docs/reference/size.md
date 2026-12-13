---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-13 06:17 UTC
generated_sha: c75879b01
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
| `scripts/` | 1,489 | 320,376 | 1,118 | 243,857 | 382 | 90,510 |
| `k8s/` | 880 | 189,503 | 0 | 0 | 0 | 0 |
| `docs/` | 236 | 131,597 | 213 | 113,425 | 89 | 26,384 |
| `hosts/` | 992 | 117,684 | 647 | 74,550 | 0 | 0 |
| `tests/` | 501 | 86,973 | 0 | 0 | 0 | 0 |
| `.claude/` | 116 | 21,531 | 110 | 18,794 | 89 | 12,347 |
| `evals/` | 60 | 9,413 | 54 | 5,773 | 41 | 1,462 |
| `.github/` | 22 | 5,837 | 18 | 5,828 | 5 | 970 |
| (root files) | 15 | 5,833 | 17 | 4,730 | 19 | 3,906 |
| `secrets/` | 16 | 1,288 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 714 | 3 | 677 | 3 | 431 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 16 | 1 | 18 |
| `ansible/` | 0 | 0 | 1,529 | 266,849 | 1,737 | 241,293 |
| `cluster/` | 0 | 0 | 1 | 1,039 | 0 | 0 |
| **Total** | 4,333 | 890,950 | 3,711 | 735,538 | 2,366 | 377,321 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,679 | 1,377 | 637 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 33,863 | 27,416 | 24,697 |
| Rules (`.claude/rules/*.md`) | 7 | 8 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 20 | 17 | 11 |

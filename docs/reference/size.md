---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-09 06:17 UTC
generated_sha: 10928be16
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
| `scripts/` | 1,397 | 303,555 | 1,191 | 267,955 | 334 | 71,707 |
| `k8s/` | 1,077 | 183,914 | 0 | 0 | 0 | 0 |
| `docs/` | 233 | 130,482 | 208 | 112,191 | 87 | 25,764 |
| `hosts/` | 984 | 117,088 | 615 | 70,000 | 0 | 0 |
| `tests/` | 494 | 85,550 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,781 | 112 | 19,823 | 83 | 11,078 |
| `evals/` | 57 | 9,084 | 53 | 5,244 | 41 | 1,462 |
| (root files) | 15 | 5,817 | 19 | 5,108 | 19 | 3,763 |
| `.github/` | 22 | 5,749 | 16 | 4,910 | 4 | 787 |
| `secrets/` | 16 | 1,282 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 711 | 3 | 677 | 3 | 415 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 1,773 | 313,333 | 1,609 | 218,186 |
| **Total** | 4,413 | 864,214 | 3,991 | 799,259 | 2,181 | 333,180 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,615 | 1,505 | 535 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,637 | 29,670 | 21,800 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 17 | 11 |

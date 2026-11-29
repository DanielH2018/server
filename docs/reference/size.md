---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-11-29 06:17 UTC
generated_sha: fa36f5d40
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
| `scripts/` | 1,298 | 283,909 | 1,186 | 276,129 | 144 | 37,494 |
| `k8s/` | 1,093 | 185,147 | 0 | 0 | 0 | 0 |
| `docs/` | 215 | 127,168 | 452 | 111,408 | 81 | 23,865 |
| `hosts/` | 955 | 112,709 | 265 | 30,288 | 0 | 0 |
| `tests/` | 477 | 83,976 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,501 | 116 | 20,948 | 74 | 8,542 |
| `evals/` | 56 | 7,245 | 53 | 4,901 | 37 | 1,051 |
| `.github/` | 22 | 5,640 | 14 | 4,253 | 4 | 627 |
| (root files) | 15 | 5,416 | 20 | 5,357 | 20 | 3,033 |
| `secrets/` | 15 | 1,253 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 690 | 3 | 674 | 3 | 370 |
| `estate/` | 2 | 187 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 2,252 | 406,763 | 1,255 | 165,528 |
| **Total** | 4,264 | 833,856 | 4,362 | 860,739 | 1,619 | 240,528 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,519 | 1,583 | 274 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,270 | 31,348 | 16,191 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 16 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 18 | 21 |

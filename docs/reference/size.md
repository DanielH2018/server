---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-11-30 06:17 UTC
generated_sha: 74acbd02d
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
| `scripts/` | 1,303 | 285,502 | 1,189 | 277,677 | 144 | 37,632 |
| `k8s/` | 1,093 | 185,119 | 0 | 0 | 0 | 0 |
| `docs/` | 215 | 127,281 | 483 | 111,933 | 81 | 23,896 |
| `hosts/` | 955 | 112,709 | 288 | 32,514 | 0 | 0 |
| `tests/` | 477 | 83,967 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,504 | 116 | 20,948 | 74 | 8,542 |
| `evals/` | 56 | 7,681 | 53 | 4,901 | 37 | 1,051 |
| `.github/` | 22 | 5,640 | 14 | 4,256 | 4 | 627 |
| (root files) | 15 | 5,416 | 20 | 5,365 | 20 | 3,064 |
| `secrets/` | 15 | 1,253 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 690 | 3 | 674 | 3 | 370 |
| `estate/` | 2 | 187 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 2,246 | 404,905 | 1,258 | 166,701 |
| **Total** | 4,269 | 835,964 | 4,413 | 863,191 | 1,622 | 241,901 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,521 | 1,587 | 275 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,273 | 31,341 | 16,209 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 16 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 18 | 21 |

---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-10 06:17 UTC
generated_sha: 28dc71c65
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
| `scripts/` | 1,397 | 303,912 | 1,233 | 274,356 | 369 | 85,221 |
| `k8s/` | 1,089 | 186,057 | 0 | 0 | 0 | 0 |
| `docs/` | 233 | 130,561 | 211 | 112,800 | 88 | 26,039 |
| `hosts/` | 985 | 117,184 | 616 | 70,523 | 0 | 0 |
| `tests/` | 497 | 85,890 | 0 | 0 | 0 | 0 |
| `.claude/` | 112 | 20,797 | 113 | 20,274 | 88 | 12,049 |
| `evals/` | 57 | 9,084 | 53 | 5,244 | 41 | 1,462 |
| (root files) | 15 | 5,821 | 19 | 5,136 | 19 | 3,881 |
| `.github/` | 22 | 5,749 | 17 | 5,744 | 5 | 920 |
| `secrets/` | 16 | 1,294 | 0 | 0 | 0 | 0 |
| `styles/` | 3 | 711 | 3 | 677 | 3 | 428 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 18 | 1 | 18 |
| `ansible/` | 0 | 0 | 1,734 | 304,014 | 1,705 | 234,790 |
| `cluster/` | 0 | 0 | 1 | 1,037 | 0 | 0 |
| **Total** | 4,429 | 867,261 | 4,001 | 799,823 | 2,319 | 364,808 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,622 | 1,529 | 609 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 32,810 | 29,891 | 24,075 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 12 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 18 | 17 | 11 |

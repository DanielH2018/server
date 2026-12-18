---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-18 06:17 UTC
generated_sha: 8bcc49f69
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
| `scripts/` | 1,487 | 318,151 | 1,207 | 260,632 | 405 | 97,715 |
| `k8s/` | 864 | 190,103 | 970 | 172,870 | 0 | 0 |
| `docs/` | 237 | 133,214 | 199 | 118,853 | 89 | 26,736 |
| `hosts/` | 998 | 117,854 | 836 | 105,871 | 0 | 0 |
| `tests/` | 503 | 85,845 | 478 | 81,455 | 0 | 0 |
| `.claude/` | 117 | 21,727 | 112 | 19,286 | 90 | 13,327 |
| `evals/` | 62 | 10,192 | 63 | 6,936 | 43 | 1,590 |
| `.github/` | 23 | 6,106 | 19 | 6,115 | 5 | 970 |
| (root files) | 15 | 5,871 | 15 | 4,964 | 19 | 4,050 |
| `secrets/` | 16 | 1,299 | 14 | 1,141 | 0 | 0 |
| `styles/` | 3 | 723 | 3 | 684 | 3 | 431 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,825 | 257,382 |
| `cluster/` | 0 | 0 | 1 | 1,025 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,118 | 0 | 0 |
| **Total** | 4,328 | 891,286 | 3,923 | 780,964 | 2,480 | 402,219 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,688 | 1,469 | 714 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 34,313 | 29,027 | 27,037 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 3 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 13 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 20 | 17 | 12 |

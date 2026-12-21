---
generated_from: scripts/docs/reference/size.py
generated_at: 2026-12-21 06:17 UTC
generated_sha: b837fffdb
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
| `scripts/` | 1,498 | 321,145 | 1,207 | 257,860 | 454 | 109,032 |
| `k8s/` | 907 | 195,248 | 1,037 | 182,423 | 0 | 0 |
| `docs/` | 239 | 133,713 | 206 | 122,332 | 91 | 29,422 |
| `hosts/` | 1,002 | 118,146 | 890 | 108,098 | 0 | 0 |
| `tests/` | 507 | 86,570 | 455 | 83,036 | 0 | 0 |
| `.claude/` | 121 | 22,332 | 111 | 20,248 | 101 | 15,318 |
| `evals/` | 62 | 10,629 | 65 | 7,415 | 44 | 1,720 |
| `.github/` | 23 | 6,106 | 21 | 5,930 | 5 | 1,014 |
| (root files) | 15 | 5,972 | 15 | 4,862 | 19 | 4,258 |
| `secrets/` | 15 | 1,314 | 14 | 1,183 | 0 | 0 |
| `styles/` | 3 | 721 | 3 | 686 | 3 | 496 |
| `estate/` | 2 | 186 | 0 | 0 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 14 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,863 | 261,217 |
| `cluster/` | 0 | 0 | 1 | 1,063 | 0 | 0 |
| `inventory/` | 0 | 0 | 5 | 1,043 | 0 | 0 |
| **Total** | 4,395 | 902,097 | 4,031 | 796,193 | 2,581 | 422,495 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,708 | 1,428 | 770 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 35,250 | 31,058 | 27,739 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 7 |
| Skills (`.claude/skills/*/SKILL.md`) | 15 | 15 | 18 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 20 | 18 | 13 |

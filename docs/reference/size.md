---
generated_from: scripts/docs/reference/size.py
generated_at: 2027-01-01 18:17 UTC
generated_sha: cedfa70849
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/size.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Repo Size

Tracked files and lines at the last commit before 00:00 UTC on the day in `generated_at`, and at the last commit before 00:00 UTC 30 and 90 days earlier. A proposal names its net complexity delta against these numbers. A line is one line of a tracked file as `git diff --numstat` counts it from the empty tree; a binary file counts as a file with no lines. The files the docs-refresh cron commits are not counted: `docs/reference/`, `docs/assets/generated/`.

## Files and lines per top-level tree

| Tree | Files today | Lines today | Files 30 days earlier | Lines 30 days earlier | Files 90 days earlier | Lines 90 days earlier |
|---|---:|---:|---:|---:|---:|---:|
| `scripts/` | 1,370 | 237,814 | 1,305 | 293,053 | 545 | 127,845 |
| `k8s/` | 918 | 154,860 | 1,093 | 185,119 | 0 | 0 |
| `hosts/` | 830 | 83,892 | 955 | 112,709 | 0 | 0 |
| `tests/` | 472 | 63,248 | 477 | 83,967 | 0 | 0 |
| `docs/` | 202 | 59,132 | 215 | 127,281 | 126 | 38,842 |
| `.claude/` | 106 | 15,793 | 112 | 20,504 | 86 | 14,286 |
| `.github/` | 24 | 5,959 | 22 | 5,640 | 6 | 1,157 |
| (root files) | 14 | 4,808 | 15 | 5,416 | 19 | 4,191 |
| `secrets/` | 121 | 1,753 | 15 | 1,253 | 0 | 0 |
| `evals/` | 44 | 1,199 | 56 | 7,681 | 44 | 1,570 |
| `styles/` | 2 | 715 | 3 | 690 | 3 | 658 |
| `estate/` | 2 | 230 | 2 | 187 | 0 | 0 |
| `.vscode/` | 1 | 15 | 1 | 15 | 1 | 18 |
| `ansible/` | 0 | 0 | 0 | 0 | 1,660 | 268,291 |
| **Total** | 4,106 | 629,418 | 4,271 | 843,515 | 2,490 | 456,858 |

## Tests and instructions

A test file is a `test_*.py` anywhere in the tree. Instruction lines are the lines of every `CLAUDE.md` plus every file under `.claude/`. A hook is a Python module directly under `.claude/hooks/`; its tests are not counted.

| Measure | today | 30 days earlier | 90 days earlier |
|---|---:|---:|---:|
| Test files | 1,465 | 1,521 | 900 |
| Instruction lines (every `CLAUDE.md` plus `.claude/`) | 26,359 | 32,273 | 21,032 |
| Rules (`.claude/rules/*.md`) | 7 | 7 | 7 |
| Skills (`.claude/skills/*/SKILL.md`) | 13 | 15 | 13 |
| Agents (`.claude/agents/*.md`) | 8 | 8 | 8 |
| Hooks (`.claude/hooks/*.py`) | 14 | 18 | 12 |

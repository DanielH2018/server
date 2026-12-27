# Claude Code Harness Articles

This page records what the repo took from two articles on running Claude Code. The repo already did
most of what they advise. The operator approved three changes, ran one trial and dropped it, kept one
house rule and asked for two measurements.

The articles, both read in full:

- [How Claude Code works in large codebases](https://claude.com/resources/articles/how-claude-code-works-in-large-codebases-best-practices-and-where-to-start),
  2026-05-14.
- [Removing harness scaffolding](https://claude.dev/blog/unhobbling-agent-harnesses/), 2026-12-08.

## What was decided

The operator decided on each proposal on 2026-12-09. The outcomes of the trial and the
measurements came later.

| Proposal | Decision |
|---|---|
| Run `/doctor prompt-audit`, make it the first step of the `scaffolding-delete-pass` skill and apply what it proposes | Approved |
| Give subagent briefs a time budget instead of a tool-call budget | Approved. A small call budget shown as a countdown cut the article's resolved rate from 100% to 41% |
| Let unattended runs report harness problems, such as a missing file or a failing credential | Approved. Triage returns a `harness_problems` field, the Renovate agent marks a `HARNESS-PROBLEM:` line, and a fan-out batch files one with `findings.py open` |
| Enable the `pyright-lsp` plugin | Declined as a rollout. A one-week trial on daniel-box ended in removing it |
| Drop "the default is no implementation comment" | Kept as house style. The repo's comments are sparse, so matching the neighbouring code gives the same result |
| Stop requiring delegation after three search calls | Measure first, before changing the rule |
| Replace the `/homelab-review` reviewer fleet with one primed agent | Measure first. The result does not support the change |

The other recommendations did not fit one operator's homelab. Two come back to mind easily:
`permissions.deny` on generated files would hide the pages under `docs/reference/` that sessions
read, and a Stop hook that proposes `CLAUDE.md` updates would add a model call at every stop.

## The language server trial

The trial ran on daniel-box from 2026-12-10 to 2026-12-17. Nothing it was meant to improve moved, so
the decision was to remove the plugin.

- Sessions called the LSP tool twice in the week.
- `grep` and `rg` calls per session-day rose about as much on daniel-box as on daniel-server, which
  had no plugin.
- CI's `pyright` hook failed on none of daniel-box's pull requests before or during the trial,
  because `scripts/dev/repo_guards.py` already runs `pyright` before `gh pr create`.
- One language server held 230-280 MiB with diagnostics only, and 1.4 GiB after one workspace query.

## The reviewer measurements

**The skeptic step changes outcomes.** Across the review ledgers to 2026-12-11, its refutations and
downgrades covered about half of the rulings since 2026-09. It refuted or called unsafe 28 of 66
proposed fixes.

**The reviewer fleet beats one primed agent.** On 2026-12-17 each `/homelab-review` reviewer's eval
cases ran three times as itself and three times as one general reviewer with the same priming:

| | Passes | Cost |
|---|---|---|
| Reviewer fleet | 32 of 33 | $3.48 |
| One primed agent | 28 of 33 | $4.24 |

The cases are small snippets with no tools, `homelab-docs-freshness-reviewer` has none, and two
cases make up the whole accuracy gap. So the result argues against collapsing the fleet. It does not
measure how much better the fleet is.

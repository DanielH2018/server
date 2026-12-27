# Opus 5.6 Article

This page records what the repo took from
[Getting the most out of Opus 5.6](https://claude.dev/blog/getting-the-most-out-of-opus-5-6/). The
setup already followed most of its advice. On 2026-12-21 the operator approved three changes and
declined five.

## The three changes

1. **Fan-out moves to Opus 5.6 and records the model each batch ran on.** A review record keeps each
   phase's model (`scripts/dev/fanout_lib/review/review_record.py:Record`), and the reviewer is
   pinned to `claude-opus-5-6` (`scripts/dev/fanout_lib/sizing.py:REVIEWER`). The `claude` build on
   the host decides which version the alias `opus` means, and versions before 2.1.354 mean 5.5.
2. **Settings name model families, not versions**, in the dotfiles repo. An entry in
   `availableModels` that names a version switches off the family name beside it. With
   `claude-opus-5-5` listed beside `opus`, `opus` runs 5.5.
3. **Rerun `/doctor prompt-audit` on Claude Code 2.1.354** and delete what it finds, after the
   simplification pass lands in both repos.

To hold `opus` on 5.5, set `ANTHROPIC_DEFAULT_OPUS_MODEL=claude-opus-5-5`.

Go back to 5.5 if `opus-medium` batches cross one of these limits after 40 batches. The baseline is
140 batches on 5.5, from 2026-11-21 to 2026-12-21.

| Measure | Opus 5.5 | Go back if |
|---|---|---|
| Median cost of a batch | $3.83 | above $5.75 |
| Ended `needs-input` | 20% | above 35% |
| Fix rounds per batch | 0.47 | above 0.70 |

## Declined

| The article says | Why not here | What would reopen it |
|---|---|---|
| Cap testing in `CLAUDE.md` | Telemetry shows no over-testing, and a hook already stops batches from running the full suite | The batch cost limit above is crossed |
| Tell the model to think independently of other agents | No batch stopped because another agent objected | A 5.6 batch stops on another agent's objection |
| Use Fable 5.2 to manage a large team of agents | Sub-coordinators only orchestrate, and Fable's tokens cost twice as much | A sub-coordinator on 5.6 loses track of its project |
| Aim for about 60 minutes | Subagent briefs already carry a time budget, and unfinished work is a bad trade for unattended batches | None |
| Ask a fresh subagent to critique visual work | The operator ruled that no session starts a review subagent on its own | A change to that ruling |

# Measuring the fan-out reviewer against bugs that shipped

The fan-out reviewer (`scripts/dev/fanout_lib/review/review_system_prompt.md`) reviews every
fan-out batch. No eval measured it against bugs that actually shipped, until the set described
here. Issue [#12382](https://github.com/DanielH2018/server/issues/12382) tracks the work.

This page carries item 1 of the 2026-12-17 review of an ambition article and an eval article,
and records where the work stands. The
decision the issue asks for is not made yet. It goes in *Decision* below once the comparison
has run.

## Why this component

The fan-out reviewer is the LLM step that runs most often in this repo. It reviewed 183 batches
in the 30 days to 2026-12-17 (`fanout.py stats --since 2026-11-17`). In the last 200 review
records it raised 942 findings, and 214 of them passed the action filter and drove fix rounds.
Its one recorded tuning is the confidence floor (`review_record.py:DECIDED: 0.5, not 0.6
(#3675)`).

Lance Martin's
[article on automating eval design](https://claude.dev/blog/automating-eval-design-and-hillclimbing/)
names
production cases as the best eval input. For a reviewer, production cases are past PRs that
shipped a bug, each paired with a healthy PR of like size.

## The plan

1. **Build the set with `/eval-builder`.** It ships in Claude Code 2.1.347. The `claude` on
   daniel-box's `PATH` is 2.1.332, which lacks `code-review eval`, so runs use the desktop
   app's build. The operator approves every case table.
2. **Compare two reviewers on the same cases.** eval-builder scores Claude Code's own
   `/code-review` under `REVIEW.md`, not the fan-out prompt. The comparison is `/code-review`,
   with a `REVIEW.md` that carries the fan-out prompt's repo rules, against the fan-out
   reviewer. Scoring the fan-out reviewer needs a small runner that makes the same `claude -p`
   call `scripts/dev/fanout_lib/review/batch_run.py` makes, plus a judge.
3. **Decide on the held-out result.**
   - If `/code-review` with `REVIEW.md` matches the fan-out reviewer, propose retiring the
     custom prompt. That is the deletion test: a maintained product plus a rules file would
     replace it.
   - If it does not match, use the set as train and test data to hill-climb
     `review_system_prompt.md`. Keep a change only when the held-out score rises by more than
     chance.

## The set

The cases live in `.claude/code-review/eval/cases.yaml`, and the run settings in
`.claude/code-review/eval/config.yaml`.

## Keeping run results

`code-review eval run` writes each run under `.claude/code-review/eval/results/` in the
worktree it runs in. The folder's `.gitignore` keeps `results/` out of git, because this repo
is public. Archiving a session removes its worktree, and the results go with it. Two paid runs
were lost that way on 2026-12-18. `code-review eval` has no flag for its results folder, only
`--eval-dir` for the whole set.

`scripts/dev/review_eval_results.py` copies the results to
`~/.local/state/code-review-eval/results/` on the host that ran them, and back:

- To keep a run, run `uv run python scripts/dev/review_eval_results.py save` after every
  `eval run` and every `eval label`. Do not archive a session until it has run `save`.
- To compare against earlier runs in a fresh worktree, run `restore` first, then
  `code-review eval show --compare` or `--history`.
- To see which runs the host holds, run `list`.

Each direction copies only the files the other side lacks or holds an older copy of, and
deletes nothing. The store is per host and per user, so `restore` finds runs saved on the
same host only.

- **Size.** 20 bug PRs and 20 healthy PRs. The first run at 20 marked 14 of the 40 cases as
  held-out test cases, drawn by chance, and the draw is committed.
- **Sources.** Three sources fed the set:
  - closed `review-leftover` findings;
  - findings and fix commits that name the batch PR that introduced the bug;
  - one fix traced from a property test.

  The `backprop.py` regression source returned nothing.
- **Bias.** Most bug PRs come from `review-leftover` issues. Each such issue records a finding
  the fan-out reviewer raised on a batch PR that merged anyway, so the set favours the fan-out
  reviewer in the comparison. Only a handful of bug PRs come from the other sources.
- **Not all fan-out batches.** Five PRs in the set did not run through the fan-out pipeline:
  one bug PR and four healthy PRs. Their rows in the case tables say so.
- **What was dropped.** A case was dropped if a reviewer could not have caught its bug from the
  diff and the repo at the PR's head. Examples are the behaviour of an external parser, and
  secret values no reviewer can read.

## Baseline

`/code-review` with no `REVIEW.md`, on `claude-opus-5-5` at level high, run
2026-12-18T14-25-45Z. The figures are lines `code-review eval show` printed:

```text
Recall      7 of 15 findings caught (2 more mostly as a nit)
Noise       7.2 comments per review of a healthy PR, 1.4 of them important
Margin      recall could be 25% to 70% with 15 findings
Cost        $133.20 for 120 reviews on claude-opus-5-5

Test cases, kept apart from tuning (totals over 14 of 14)
Recall      3 of 7 findings caught
Noise       6.5 comments per review of a healthy PR, 1.9 of them important
Margin      recall could be 16% to 75% with 7 findings
```

The margins are wide, so the numbers are rough. The 56 important comments on healthy PRs are
not labelled yet, and they count as noise until someone labels them real.

## What is left

- **A second unchanged run,** to measure chance, at about the same cost as the baseline.
- **A `REVIEW.md`** holding the fan-out prompt's repo rules, then a `/code-review` run under it.
- **The fan-out reviewer runner,** scored on the same 40 cases. `fanout.py stats --since
  2026-11-17` reports a mean review cost of $4.61 and a median of $3.57.
- **A fresh session for any tuning.** The session that built the set has seen the held-out
  cases, so it cannot tune against them fairly.

Every paid run waits for the operator's go-ahead. `code-review eval show` prints its cost and
billing first.

## Decision

Not made yet. The comparison above decides it.

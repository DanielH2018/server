# Measuring the fan-out reviewer against bugs that shipped

The fan-out reviewer (`scripts/dev/fanout_lib/review/review_system_prompt.md`) reviews every
fan-out batch. This page describes the eval set that measures it against bugs that shipped, and
the comparison with Claude Code's own `/code-review`. Both reviewers caught the same number of
held-out findings. *Decision* has what follows from that. Issue
[#12382](https://github.com/DanielH2018/server/issues/12382) holds the history.

This page carries item 1 of the 2026-12-17 review of an ambition article and an eval article.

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

1. **Build the set with `/eval-builder`.** It ships in Claude Code 2.1.347 and later.
   The operator approves every case table.
2. **Compare two reviewers on the same cases.** eval-builder scores Claude Code's own
   `/code-review` under `REVIEW.md`, not the fan-out prompt. The comparison is `/code-review`,
   with a `REVIEW.md` that carries the fan-out prompt's repo rules, against the fan-out
   reviewer. A runner scored the fan-out reviewer: it made the same `claude -p` call
   `scripts/dev/fanout_lib/review/batch_run.py` makes, and added a judge. The runner,
   `scripts/dev/reviewer_eval.py`, was deleted on 2026-12-22, once the comparison had its result.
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

## Keeping run results

`code-review eval run` writes each run under `.claude/code-review/eval/results/` in the
worktree it runs in. The folder's `.gitignore` keeps `results/` out of git, because this repo
is public. Archiving a session in the desktop app removes its worktree, and the results go with
it. Two paid runs were lost that way on 2026-12-18. `code-review eval` has no flag for its
results folder, only `--eval-dir` for the whole set.

The host keeps a copy at `~/.local/state/code-review-eval/results/`, for its own user only. The
worktree pruner copies unsaved results there before it removes a worktree, and archiving a session
does not. From the worktree that ran the eval:

- To keep a run, copy it to the host before you archive the session. Do this after every
  `eval run` and every `eval label`:

    ```bash
    mkdir -p ~/.local/state/code-review-eval/results
    cp -ru .claude/code-review/eval/results/. ~/.local/state/code-review-eval/results/
    ```

- To compare against earlier runs in a fresh worktree, copy them back, then run
  `code-review eval show --compare` or `--history`:

    ```bash
    mkdir -p .claude/code-review/eval/results
    cp -ru ~/.local/state/code-review-eval/results/. .claude/code-review/eval/results/
    ```

The fan-out reviewer's own reviews are under `~/.cache/reviewer-eval/fanout/` on the hosts that ran
them. Opening a held-out case's file there spoils it as a fair check.

## The comparison

Every review and judge ran on `claude-opus-5-6` and Claude Code 2.1.354, on 2026-12-21 and
2026-12-22. Each PR was reviewed 3 times, so each row is 120 reviews.

| Reviewer | Tuning findings | Held-out findings | Noise on healthy tuning PRs | Cost |
|---|---|---|---|---|
| `/code-review`, run 1 | 9 of 15 | 3 of 7 | 6.9, 2.3 important | $125.62 |
| `/code-review`, run 2 | 9 of 15 | 3 of 7 | 6.7, 2.3 important | $123.60 |
| `/code-review` with `REVIEW.md` | 9 of 15 | 3 of 7 | 8.2, 2.3 important | $134.78 |
| Fan-out reviewer | 6 of 15 | 3 of 7 | 7.5, 2.8 actionable | $158.24 |

Noise is comments per review of a PR with no known bug. Costs are what the runs would cost at
API prices; they were billed to the subscription.

- **Chance is small for `/code-review`.** Its two unchanged runs put chance at up to 1 of 15
  tuning findings and 1 of 7 held-out ones.
- **`REVIEW.md` did not help.** It held the fan-out prompt's repo rules. It caught nothing more,
  and noise rose from 6.78 to 8.23 comments a review, which is more than chance.
- **The tuning gap is three findings.** `/code-review` caught all three in every run. The
  fan-out reviewer raised two of them in all of its reviews, but mostly below the action filter
  (`scripts/dev/fanout_lib/review/review_record.py:actionable`). It raised the third in one
  review of three. So most of the gap is how it grades a finding, not whether it finds it.
- **The judge's calls were checked by hand** on the tuning cases, for the findings the fan-out
  reviewer never caught and for a sample of its catches. None was wrong.

### Limits

- **The held-out group is small.** With 7 findings, 3 caught could mean a true rate of 16% to
  75%. A match on it means that neither reviewer is shown to be better.
- **The fan-out reviewer's own chance is not measured.** It had one pass, so 9 against 6 on the
  tuning cases is not a proven lead.
- **The two scores use different judges and bars.** `/code-review` counts a finding raised as
  important in 2 of 3 reviews. The runner counts one that passes the action filter in 2 of 3.
- **Effort differs.** `/code-review` ran at level high, and the fan-out reviewer at medium, each
  as it is used.
- **The prompt was scored on Opus 5.6 only.** The eval says nothing about how it does on
  Opus 5.5, which the live fan-out reviewer ran on until 2026-12-22.
- **The set favours the fan-out reviewer,** as *The set* explains. The fan-out reviewer also
  reads the issue text, which `/code-review` does not. It did not come out ahead with either.
- **The runner leaves out one input:** the note a batch reviewer gets about tests that pass
  without the change.
- **The fan-out pass spans two hosts and two sets of user-level files.** 50 reviews ran on
  daniel-box and 70 on daniel-server. Commit `e73d0a63` in the dotfiles repo removed general
  style advice from the user-level instructions once 51 reviews were done. The pass finishes one case before the
  next, so its two parts cover different cases and cannot be compared. An earlier dotfiles change
  falls between `/code-review` run 2 and the `REVIEW.md` run.
- **Noise is not labelled.** An important comment on a healthy PR can be a real bug nobody
  recorded. None has been checked.

### An earlier run on Opus 5.5

Run 2026-12-18T14-25-45Z scored `/code-review` with no `REVIEW.md` on `claude-opus-5-5`: 7 of 15
tuning findings and 3 of 7 held-out ones. Its results are lost, so it cannot be compared with the
runs above.

## Running it again

- Every paid run waits for the operator's go-ahead. `code-review eval show` prints its cost and
  billing first.
- Run it on daniel-server. The reviewers run the old PRs' test suites, which overloaded
  daniel-box on 2026-12-21.
- `code-review eval` scores `/code-review` alone. Scoring the fan-out reviewer again needs a new
  runner; the deleted one is in git history at `a680fd40c`.
- Use one Claude Code build and one model for every run you compare.
- Tune only in a session that has not opened `cases.yaml`, because the held-out cases are in it.

## Decision

**The custom prompt stays, and its severity grading is fixed.** The operator ruled this on
2026-12-22 ([#12897](https://github.com/DanielH2018/server/issues/12897)). The two reviewers
match on the held-out cases, and the rule in *The plan* made retiring the prompt the proposal on
a match. `/code-review` would first have had to supply what the pipeline reads from the reviewer:
a severity and a confidence for each finding, and `operator_ruling`.

**The reviewer follows the rule on the two cases it came from.** That is all the check below
shows. It does not show that the reviewer catches more elsewhere. The fan-out reviewer graded no
held-out finding mostly below the action filter, so a full pass has no held-out score to gain
from this change.

**The live reviewer runs on Opus 5.6, the model the eval scored.** The operator ruled on
2026-12-22 to move it without a paid pass on Opus 5.5
([#12898](https://github.com/DanielH2018/server/issues/12898)).
`scripts/dev/fanout_lib/sizing.py:REVIEWER` holds the model as a full ID.

### What the saved reviews showed

The fan-out reviewer raised two of its missed tuning findings in all six of their reviews, and
graded them `low` in four. The four `low` grades and the two `medium` ones describe the same
defects. What the four share is a remark that the change already admits the gap: the pull request
filed it as a follow-up, or a documented list of known limits came close to covering it. In both
`medium` reviews the reviewer noted the same admission and graded by effect anyway.

The prompt said how to grade a `design` finding and gave no rule for a `correctness` one. It says
that admitting a gap does not lower its severity.

**The change should add few fix rounds.** Of the 71 `correctness` findings graded `low` at
confidence 0.5 or more on healthy tuning PRs, none says that the change admits the gap. One comes
close, by citing a later planned pull request. The 20 production review records with findings
saved from 2026-12-19 to 2026-12-22 hold 8 more such findings, and none of those says it either.
All 79 were read by hand.

**A broader rule was left out.** It would have graded `medium` any finding where a realistic input
gives a wrong result. Read by hand, roughly a third of those 71 healthy findings would then reach
a fix round, on top of 2.8 actionable findings a review. It would not have caught any other tuning
finding, because the fan-out reviewer never raised the rest at `low`.

### The check of the grading rule

On 2026-12-22 the two tuning cases behind the rule were reviewed three times each with the changed
prompt, for $6.41 at API prices. Both findings count as caught, where neither did before.

| Case | Graded `medium` before | Graded `medium` with the rule | Actionable findings a review, before | With the rule |
|---|---|---|---|---|
| pr-6640 | 1 of 3 | 3 of 3 | 5, 8, 6 | 4, 6, 4 |
| pr-6427 | 1 of 3 | 2 of 3 | 5, 4, 4 | 5, 7, 6 |

- **The reviews apply the rule.** All three of pr-6640 say that the pull request defers the gap to
  a follow-up, and grade it by effect anyway.
- **It is not followed every time.** One review of pr-6427 still graded the finding `low`, and
  noted that the list of known limits nearly covers it.
- **Six reviews are few,** so part of the difference can be chance. The user-level instruction
  files on daniel-server also changed between the two sets of reviews.
- **Noise on healthy PRs was not measured.** Fix rounds a batch in production are the measure:
  `fanout.py stats --by-rung` prints them.

The reviews are in `~/.cache/reviewer-eval/grading-12897/` on daniel-box.

# Measuring the Fan-Out Reviewer

The fan-out reviewer (`scripts/dev/fanout_lib/review/review_system_prompt.md`) reviews every
fan-out batch. An eval set of pull requests that shipped a bug measures it against Claude Code's
own `/code-review`. Both caught the same number of held-out findings, and the operator kept the
custom prompt with a fix to how it grades severity. The cases are in
`.claude/code-review/eval/cases.yaml`, and the run settings in `config.yaml` beside it.

## Decision

**The custom prompt stays, and its severity grading is fixed** (operator ruling 2026-12-22). The two
reviewers match on the held-out cases. `/code-review` would first have to give the pipeline what it
reads from the reviewer: a severity and a confidence for each finding, and `operator_ruling`. The
live reviewer runs on Opus 5.6, the model the eval scored (operator ruling 2026-12-22);
`scripts/dev/fanout_lib/sizing.py:REVIEWER` holds the model.

## The result

Every review and judge ran on `claude-opus-5-6` on 2026-12-21 and 2026-12-22. Each PR was reviewed
3 times.

| Reviewer | Tuning findings | Held-out findings | Noise on healthy tuning PRs | Cost |
|---|---|---|---|---|
| `/code-review`, run 1 | 9 of 15 | 3 of 7 | 6.9, 2.3 important | $125.62 |
| `/code-review`, run 2 | 9 of 15 | 3 of 7 | 6.7, 2.3 important | $123.60 |
| `/code-review` with `REVIEW.md` | 9 of 15 | 3 of 7 | 8.2, 2.3 important | $134.78 |
| Fan-out reviewer | 6 of 15 | 3 of 7 | 7.5, 2.8 actionable | $158.24 |

Noise is comments per review of a PR with no known bug. The held-out group is small, so a match
means that neither reviewer is shown to be better. Most bug PRs come from the fan-out reviewer's own
leftover findings, so the set favours it.

### What the saved reviews showed

The fan-out reviewer raised two of its missed tuning findings in all of their reviews, and mostly
graded them `low`. Each of those `low` grades rested on the change admitting the gap, in a follow-up
or a list of known limits. The prompt says that admitting a gap does not lower its severity.

**The reviewer follows that rule on the two cases it came from.** On 2026-12-22 each was reviewed
three more times with the changed prompt, for $6.41. Five of the six reviews graded the finding
`medium`, against two of six before, so both findings count as caught. The check does not show that
the reviewer catches more elsewhere, and it did not measure noise on healthy PRs.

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

## Running it again

- Every paid run waits for the operator's go-ahead. `code-review eval show` prints its cost and
  billing first.
- Run it on daniel-server. The reviewers run the old PRs' test suites, which overloaded
  daniel-box on 2026-12-21.
- `code-review eval` scores `/code-review` alone. Scoring the fan-out reviewer again needs a new
  runner; the deleted one is in git history at `a680fd40c`.
- Use one Claude Code build and one model for every run you compare.
- Tune only in a session that has not opened `cases.yaml`, because the held-out cases are in it.

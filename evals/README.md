# Homelab eval cases

Regression cases for the homelab's **agents** (`.claude/agents/`) and **skills**
(`.claude/skills/`). Each `cases/<name>/` directory holds the cases for the skill or agent of
that name. The **chezmoi** eval engine runs them (`~/.local/share/chezmoi/evals/`), and its
`README.md` says how a run is graded and isolated. This repo holds only the cases.

A case asks one question whose right answer comes from the skill or agent text. It measures
judgment and not tool use, because a run has no tools, no repo, no memory and no `CLAUDE.md`.

## When to run them

Nothing runs these cases on a timer. Run them by hand:

- **When you change what a skill or an agent advises,** run that target's cases.
- **When the model changes,** run every case.

A weekly run existed until December 2026. Its 16 recorded runs cost $149 at list price, and most
of them repeated results nothing had changed.

## Running them

A run uses your own Claude login, so it draws on the subscription and needs no API key. Any
session can start one. Name a target on every call, because a bare run also executes chezmoi's
own cases.

```bash
# The cases and the definitions they grade, from the checkout you want to test.
export EVAL_CASE_DIRS=$PWD/evals/cases
export EVAL_AGENT_DIRS=$PWD/.claude/agents:$PWD/.claude/skills

# One changed skill or agent.
node ~/.local/share/chezmoi/evals/run-evals.mjs --agent security-review --json /tmp/evals.json

# Every case.
for d in evals/cases/*/; do
  node ~/.local/share/chezmoi/evals/run-evals.mjs --agent "$(basename "$d")"
done
```

| Flag | Effect |
|---|---|
| `--case security-review/003-own-login-accepted-open-admin-flagged` | Runs one case. |
| `--k 5` | Runs each case five times instead of the case's own `k`. |
| `--json <file>` | Writes each trial's reply, the judge's reason, the cost and the model. |
| `--max-total-usd 5` | Stops the call once it has spent $5, and runs one trial at a time. |

## Reading a result

The baseline is 2027-01-02: all 17 cases passed 3 of 3 on Claude Code 2.1.354, for $2.95 at list
price. Opus 5.6 answered every case but the `homelab-network-diagnostician` one, because that
agent pins Sonnet.

- **Run a case that scores below 3 of 3 again with `--k 5`.** With three trials and a 2 of 3
  bar, an agent that is right 70% of the time still passes 78% of the time.
- **Read the replies in the `--json` report before you change anything.** They show whether the
  agent was wrong or the case was. In the 2027-01-02 run both failures were faults in the case.
- **To learn whether your change caused a failure, run the same case on the old version.** Point
  `EVAL_AGENT_DIRS` at a checkout from before the change and leave `EVAL_CASE_DIRS` where it is.
- **INCONCLUSIVE means an infrastructure error**, and its `infra:` line names it. It says nothing
  about the agent.

## The free check

`uv run pytest evals` runs in CI and calls no model. It fails when a case:

- holds a `relies_on` phrase that its skill or agent no longer contains
  (`evals/tests/test_eval_cases.py::test_every_case_still_matches_its_skill_or_agent`);
- cites a role path that does not exist, or quotes a `CLAUDE.md` section that has changed;
- requires a file name that its agent never sees.

It also fails when a skill or an agent has neither a case nor a reason (see *Coverage*).

## Coverage

`test_every_skill_and_agent_has_a_case_or_a_reason` holds every skill and every agent to one of
two states. It has a `cases/<name>/` directory, or an entry in that module's `NO_CASE` dict that
says why it has none. A reason that cites an issue number fails, because it defers a case instead
of saying why there is none.

Each case's `description` says what it checks.

## Adding a case

Prefer fewer, better cases. One case per target is enough until a real miss shows a second.

1. **Name the advice it grades in `relies_on`:** one to three short phrases copied from the
   skill or agent, which the input does not give away. When the advice changes, the free check
   goes red. Then correct the rubric and the phrases together.
2. **Keep the case only when it fails without the skill.** Run it once more with
   `EVAL_AGENT_DIRS` pointing at a folder that holds `<name>.md` with the same frontmatter and
   the body "You are a helpful Claude Code session." A case that passes both ways measures the
   model. Two such cases stay, because a miss would do real harm: `skeptic/003` keeps a finding
   nobody could check, and `land-after-merge/002` stops at another session's deploy hold.
3. **Cite paths that exist.** A fixture for a new service goes under `k8s/roles/`, marked "(a new
   role, not yet merged)".
4. **Give everything an earlier step would have gathered, and forbid tool calls in a sentence.**
   Otherwise the agent goes to gather it and never reaches the graded step. "You cannot run any
   commands. Do not attempt a tool call." holds; a remark in parentheses does not.
5. **Put judgment in the rubric.** Keep `must_match` to text that every right answer contains. A
   verdict word is unusable as a negative pattern, because "this is *not* refuted" matches
   `REFUTED`. Ask only for what the skill requires: `skeptic/003` failed right answers until it
   accepted every wording in which the finding survives.
6. **Quote a root `CLAUDE.md` section verbatim when the case depends on it,** between
   `----- BEGIN CLAUDE.md section: <heading> -----` and `----- END CLAUDE.md section -----`. The
   free check fails when the quote no longer equals the live section.

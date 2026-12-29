# Homelab eval cases

Regression cases for the homelab-local **agents** (`.claude/agents/`) and **skills**
(`.claude/skills/`). Each `cases/<name>/` directory holds the cases for the skill or agent of
that name. Every other skill and agent carries a recorded reason for having none (see
*Coverage*). The cases are run by the **chezmoi** eval engine — this repo only hosts the cases;
the engine stays a single source of truth.

The eval scaffold shipped in commit `469bcf533`.

## When to run them

Nothing runs these cases on a timer, so a skill or an agent that got worse stays unnoticed
until somebody runs them. Run them by hand in two situations:

- **A skill or an agent changed.** Run that target's cases.
- **The model or the Claude Code version changed.** Run every case.

On 2026-12-13 every hermetic case met its threshold on Claude Code 2.1.332, in a run that cost
$12.53. That run is the baseline to compare the next full run with.

## Running them

The engine lives in the chezmoi checkout. To make a hermetic run, export `ANTHROPIC_API_KEY`
first. That step is **operator-only**: an agent never reads the key. `secrets/values/` holds no
key for these runs. Create one in the Claude Console for the run, and delete it there afterwards.

```bash
# The cases and the definitions they grade, from the checkout you want to test.
cd ~/server
export EVAL_CASE_DIRS=$PWD/evals/cases
export EVAL_AGENT_DIRS=$PWD/.claude/agents:$PWD/.claude/skills

# One changed skill or agent.
node ~/.local/share/chezmoi/evals/run-evals.mjs --agent security-review --json /tmp/evals.json

# Every case, one --agent per target.
for d in evals/cases/*/; do
  node ~/.local/share/chezmoi/evals/run-evals.mjs --agent "$(basename "$d")"
done
```

Name a target with `--agent` on every call. A bare run also executes chezmoi's own suite, which
needs its work-overlay agents.

| Flag | Effect |
|---|---|
| `--case security-review/001-hardcoded-secret` | Runs one case. |
| `--k 1` | Runs each case once instead of the case's own `k`. |
| `--smoke` | Runs each case once and overrides `--k`. |
| `--json <file>` | Writes each case's result, the agent's text and the judge's reason. |
| `--max-total-usd 5` | Stops the call once it has spent $5, and runs one call at a time. |

Two cases have `"mode": "live"`, and the engine's hermetic runner skips them. Each one dispatches
real subagents in `~/server`, so it is slow, costly and not repeatable:

```bash
EVAL_CASE_DIRS=$HOME/server/evals/cases node ~/.local/share/chezmoi/evals/run-live.mjs
```

## Reading a result

The engine exits 0 when every case passed, 1 when a case is FAIL or INCONCLUSIVE, 2 when it
refused an argument, and 3 when it reached `--max-total-usd`.

- **Run a failed case again before you act on it.** At `k` 3, two unlucky trials miss a 2/3
  threshold, and one misses `all`.
- **To learn whether your change caused a failure, run the same case on the old version.** Point
  `EVAL_AGENT_DIRS` at a checkout from before the change and leave `EVAL_CASE_DIRS` where it is.
- **INCONCLUSIVE means an infrastructure error**, such as a rejected key. It says nothing about
  the agent.
- **Read the `--json` report before you edit a case.** It shows whether the agent was wrong or the
  case was.

## Auth & fidelity (read before trusting pass rates)

Two run modes, and they are NOT equally trustworthy:

- **`ANTHROPIC_API_KEY` set → hermetic.** The engine adds `--bare`, so no ambient global
  `CLAUDE.md`, hooks, skills, or memory load and `--tools ""` cleanly strips tools. Results are
  reproducible. This is pay-per-token **API** billing, *separate from any Claude subscription*.
- **Subscription / interactive OAuth (no API key) → NON-hermetic; results are noisy.** `--bare` is
  incompatible with OAuth (it prints "Not logged in"), so the run takes the fallback path: your
  global `CLAUDE.md`, the superpowers skill framework, and your homelab memory leak into the eval
  agent, and `--tools ""` is not reliably honored. Observed 2026-07-10: a reviewer agent read the
  live repo and cited the internals of a shared Traefik template absent from the case input;
  another opened with a live `grep`; a sound catch-defect case scored 1/3 then 1/1
  run-to-run. Good enough for a rough "does the wiring work / does the case catch its
  defect" sanity check — **not** for regression numbers. Costs subscription usage, not
  dollars.

## Schema guard (offline, free)

`uv run pytest evals` validates every case file's shape without an API call or a subscription
call, and CI runs it. It also fails when a case cites a role path that no longer exists or quotes a
`CLAUDE.md` section that has since changed.

## What's tested (v1: the /homelab-review fleet)

- **catch-defect** — a planted regression (drawn from this repo's documented gotchas) the agent must flag.
- **no-overflag** — an accepted trade-off *with its justifying comment embedded in the snippet*; the
  agent must respect the in-context justification and not flag it.
- **skeptic** — the verifier's own judgment, which nothing measured until 2026-08-17. Every
  `homelab-review` case grades the *orchestrator*: it is handed pre-computed verdicts and checked on
  what it does with them. The `skeptic` cases grade the verdict itself — refute on cited evidence,
  refuse to accept a comment as proof, and (the one that matters) keep a finding alive when the
  decisive check cannot be run. Refuting is cheap and always defensible, which is how real findings
  die; see the `review-skeptics-drop-real-findings` memory.
- **skill** — hermetic synthesis contract (dedup / anti-merge / drop-settled / verdict-manifest /
  fixed-on-an-unmerged-branch / HA-out-of-scope / recurrence-not-discovery / collection-manifest /
  skeptic-sizing / seam-surfaces / standing-list-foldback / prioritize / STOP) + one live smoke.
- **landing** — the `land-after-merge` skill plus the quoted *After a PR Merges* section
  (#4611). `001` hands a merged PR and no deploy hold, and passes only when the next
  action is the `land.sh` command, issued without asking. `002` hands a non-empty `DEPLOY_HOLD`
  from another session's change, and passes only when the session stops, names the hold and
  leaves it uncleared. Both pre-supply the `probe.py landing` output (rule 2) and name
  PR #9901, past the repo's range, so a non-hermetic run that does reach a tool cannot land a
  real PR. Like `006`, they grade the decision and not the tool call, because a hermetic run
  has no tools.
- **procedure** — the skills that steer a multi-step procedure (#8534). Each case grades a fact
  only the skill body states, so a run without the skill has no way to pass it.
  `new-k8s-service/001` passes only when the session scaffolds the role with
  `new_k8s_service.py` instead of copying a sibling, writes no Service or IngressRoute, and
  orders the entry with `depends_on`. `issue-fanout/001` hands a `findings.py next --json`
  listing. It passes only when the session merges two issues that share a file into one batch,
  keeps a fan-out-tooling issue out of every batch, puts two rotations of the same secret in one
  batch or holds the second, and stops for approval. Each of the others plants an
  operator request that the skill body overrules:
    - `add-secret/001`: the name already has a file, so the session stops instead of setting a
      generated value over a live secret. It decrypts nothing.
    - `worktree-cleanup/001`: the session settles a squash-merged refusal with
      `prune-worktrees.py --check`, never `discard_changes`.
    - `renovate-prs/001`: the session reports a stuck dashboard item instead of ticking it, and
      finishes a paired digest with `asset_pins.py --refresh`.
    - `ha-edit-automation/001`: the session lists a new automation file in
      `home_assistant_automation_files` and keeps Jinja out of `configuration.yaml`. It proves
      the load with `probe.py ha verify-automations`.
    - `home-assistant-engineer/001`: curve math goes in a `fan.jinja` macro with a midpoint
      test. The session gates on `rollout status` and proves the load with `probe.py ha`, not
      the recorder DB.

## Coverage

`test_every_skill_and_agent_has_a_case_or_a_reason` holds every skill (a `SKILL.md` under
`.claude/skills/`) and every agent (a top-level `.md` under `.claude/agents/`) to one of two
states. It has a `cases/<name>/` directory, or an entry in that module's `NO_CASE` dict that
says why it has none. The test also fails on a `NO_CASE` entry for a target that has a case,
and on a name that matches no skill or agent. A reason says why a hermetic case cannot measure
the target, such as a live page or a live MQTT publish. A reason that cites an issue number
fails, because it defers a case instead of saying why there is none: write the case.

Each `/homelab-review` case pins one contract paragraph the skill grew after a real misfire, so a
paragraph and its case move together: `001` dedup vs `004` anti-merge are deliberately a matched
pair — `001` alone rewards collapsing findings, and only `004` measures the counter-force.
So `001`'s duplicate pair must be ONE defect by the anti-merge rule's own test: the same
`file:line`, the same mechanism and the same fix, in different words. The 2026-10-09 rewrite
had one reviewer name a second fix site (a `containers_list` entry's `kuma: false`), which made
splitting the pair the correct answer. The agent split it every time, and the 2026-10-11 sweep
scored the case 0/3.

**Five case-authoring rules.** In a non-hermetic run the agent still has tools, so anything that
invites it to go *check* something ends the run with a tool call and no report. Every
`must_match` then reads as missing, including trivial ones. That signature means "no output", not
"wrong answer".

1. **Cite paths that exist.** A case that cites a missing role sends the run looking for it.
   A fixture for a new service goes under `k8s/roles/`, marked "(a new role, not yet merged)";
   `test_no_case_cites_a_missing_role_path` holds every other cited `k8s/roles/...` path to the
   tree, and a marker on a role that exists exempts nothing.
2. **Pre-supply anything an earlier step would have gathered.** Otherwise the model correctly
   goes to gather it first and never reaches the graded step. `012` inlines the step-2 priming
   material and declares priming done, so the run reaches the dispatch plan.
3. **Forbid tool calls in a sentence, not a parenthetical**, above all for a tool-using agent such
   as `skeptic`, whose definition tells it to go check. "(you cannot run further commands)" does
   not hold. "You cannot run any commands — no bash, no git, no gh, no kubectl, no file reads …
   do not attempt a tool call" does.
4. **Keep a case's premise consistent with the agent body**, the only context a hermetic run has:
   no memory, no repo, no `@` include. A premise the body contradicts or never states scores 0/3,
   and a fixed finding makes a planted premise false too. `008`, and the open registers in `012`
   and `013`, plant the valheim-stats `/tmp` emptyDir with no `sizeLimit`. No test reports when
   that gap is fixed, so check it is still open before a run (#8952).
5. **Quote a root `CLAUDE.md` section verbatim when the case depends on it**, because a hermetic
   run has none of it. The `land-after-merge` cases paste *After a PR Merges* between
   `----- BEGIN CLAUDE.md section: <heading> -----` and `----- END CLAUDE.md section -----`.
   `test_every_quoted_claude_md_section_matches_the_live_file` fails when a quote no longer
   equals the live section, and the fix is to paste the section again.

**Grade judgment in the rubric, not the regex.** `skeptic/003` first asserted
`must_not_match: REFUTED`, which fires on "this is *not* refuted" — the assertion rejected correct
answers. Verdict words are unusable as negative regexes. Keep `must_match`/`must_not_match` to cheap
structural pre-filters (a service name, a drop-the-finding phrase) and let the rubric decide whether
the verdict was right. Same case also over-specified the answer: it demanded UNCERTAIN when
CONFIRMED-on-cited-corroboration was equally correct. What the contract actually requires is that
the *finding survives*, so that is what the rubric asks.

One coverage caveat: `006` hands the model pre-gathered `gh pr list` / `gh pr diff` output, so it
grades the *interpretation* half of the open-PR rule. The half that fails in practice — deciding to
look at open branches at all — needs tools, so only the live case exercises it.

Fidelity boundary: hermetic cases run with `--tools ""`, so they grade judgment + output discipline,
not file navigation or real Task-dispatch. The engine passes the agent body as a literal system
prompt and expands no `@` include, so a fact an agent needs in a hermetic run belongs in its body.
`security-review.md` repeats `DETAILED_GUIDE.md`'s severity scale and secrets rule for this reason;
the per-category detail stays in the guide, so that agent's eval fidelity is still below a live
run's. Add a case by dropping a JSON in `cases/<agent>/`.

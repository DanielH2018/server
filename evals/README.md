# Homelab eval cases

Regression cases for the homelab-local **agents** (`.claude/agents/`) and **skills**
(`.claude/skills/`). Each `cases/<name>/` directory holds the cases for the skill or agent of
that name. Every other skill and agent carries a recorded reason for having none (see
*Coverage*). The cases are run by the **chezmoi** eval engine — this repo only hosts the cases;
the engine stays a single source of truth.

The eval scaffold shipped in commit `469bcf533`.

## Running (needs the chezmoi checkout)

```bash
# hermetic tier — all homelab agent + skill cases. One --agent per target so the run
# loads ONLY homelab agents; a bare run without --agent also executes chezmoi's own
# builtin suite (and needs its work-overlay agents present).
export EVAL_CASE_DIRS=$HOME/server/evals/cases
export EVAL_AGENT_DIRS=$HOME/server/.claude/agents:$HOME/server/.claude/skills
for d in $HOME/server/evals/cases/*/; do
  node $HOME/.local/share/chezmoi/evals/run-evals.mjs --agent "$(basename "$d")"
done

# filters + cheap iteration
… run-evals.mjs --agent security-review        # one agent
… run-evals.mjs --smoke                         # k=1 everywhere (overrides case k)
… run-evals.mjs --k 1                           # force k=N for every case (smoke > --k > case k)
… run-evals.mjs --case security-review/001-hardcoded-secret
… run-evals.mjs --agent security-review --json report.json   # + machine-readable report (see caveat below)

# live smoke (manual, costly, non-deterministic — real subagent dispatch in ~/server)
EVAL_CASE_DIRS=$HOME/server/evals/cases \
  node $HOME/.local/share/chezmoi/evals/run-live.mjs
```

## Auth & fidelity (read before trusting pass rates)

Two run modes, and they are NOT equally trustworthy:

- **`ANTHROPIC_API_KEY` set → hermetic.** The engine adds `--bare`, so no ambient global
  `CLAUDE.md`, hooks, skills, or memory load and `--tools ""` cleanly strips tools. Results are
  reproducible — the mode the harness (and CI) is designed for. This is pay-per-token **API**
  billing (single-digit dollars for a full `k=3` sweep), *separate from any Claude subscription*.
- **Subscription / interactive OAuth (no API key) → NON-hermetic; results are noisy.** `--bare` is
  incompatible with OAuth (it prints "Not logged in"), so the run takes the fallback path: your
  global `CLAUDE.md`, the superpowers skill framework, and your homelab memory leak into the eval
  agent, and `--tools ""` is not reliably honored. Observed 2026-07-10: a reviewer agent read the
  live repo and cited the internals of a shared Traefik template absent from the case input;
  another opened with a live `grep`; a sound catch-defect case scored 1/3 then 1/1
  run-to-run. Good enough for a rough "does the wiring work / does the case catch its
  defect" sanity check — **not** for regression numbers. Costs subscription usage, not
  dollars.

The weekly sweep runs `evals/tool_check.py` first. It starts a graded session and a judge with the
engine's own flags and no key, and refuses the sweep when either is offered a tool beyond the
judge's `StructuredOutput`. It costs nothing, so run it by hand after a Claude Code or engine
upgrade: `uv run python evals/tool_check.py`.

`--json report.json` dumps each case's aggregate + per-run detail. Only persist/commit it as a
baseline from a **hermetic** (API-key) run — a subscription run's numbers are noisy per the above,
so a committed subscription baseline would trend noise, not regressions.

## Schema guard (offline, free)

`uv run pytest evals` validates every case file's shape without an API call or a subscription
call. The LLM run above is manual — see **Auth & fidelity** for its cost and its trust caveats.

## Trend tracking (cross-run)

A single `--json` report is point-in-time. `trend.py` rolls hermetic reports into
`evals/history.json` across runs, so a case that was reliably passing and drops shows up as a
**regression** instead of looking like a one-off flake:

```bash
# after a hermetic run that wrote report.json:
node $HOME/.local/share/chezmoi/evals/run-evals.mjs --agent security-review --json report.json
uv run python evals/trend.py report.json --epoch "opus-4.8/cc-2.0"  # append + flag REGRESSED / RECOVERED / FLAKY / STABLE
uv run python evals/trend.py report.json --no-write                 # report only, don't touch history
```

- Records **hermetic** runs only — `--mode subscription` prints current FAILs but never writes
  (subscription numbers are too noisy to trend, per **Auth & fidelity** above).
- **Tag the worker epoch** (`--epoch "<model>/<coding-agent-version>"`, or the `CLAUDE_EVAL_EPOCH`
  env var). The eval holds the model + agent as a fixed worker; a regression that coincides with a
  **worker change** (a model or Claude Code upgrade) is likely the worker, not the harness, so the
  summary annotates a regression that crosses an epoch boundary (`epoch e1 -> e2`). Rerun the
  hermetic sweep after any worker upgrade so the baseline is comparable — an untagged run records
  `epoch: "unknown"`.
- **Records each run's cost** under the `_runs` key: one `{ts, mode, epoch, costUsd}` entry per
  run, where `costUsd` sums every case report's `costUsd`, so it equals the engine's
  `sweep cost:` line (or the sum of those lines over a multi-agent report). A report with any case
  missing `costUsd`, such as one from before the engine priced its calls, records `null`, not 0.
- **Refuses a run with no healthy trial in any case**, such as one where the API rejected the
  key for every trial. Such a run measured nothing, so `trend.py` writes no row, prints the
  infra reasons and exits 2. The weekly sweep reports that exit as down and publishes nothing.
  A run where only some cases are INCONCLUSIVE is still recorded, with `thresholdMet: null` on
  those cases.
- Exits non-zero if any case **regressed** — usable as a gate. A miss is a regression only when
  the trend can attribute it: the case was **STABLE** before this run, or it also missed the run
  before. At k=3 trials and a 2/3 threshold one unlucky trial is a miss, so a single miss after a
  mixed window reports **FLAKY** and exits 0 (#5796). Every below-threshold case still prints, as
  one or the other.
- **STABLE** = met threshold in the last `--stable-n` (default 3) hermetic runs.
  `trend.py --skip-list --epoch <epoch>` prints the cases STABLE within that epoch, one per
  line, for the engine's `--skip-file`. It prints none when the epoch differs from the last run's
  or no full run is recorded in the last 27 days. The weekly sweep passes the list on every call
  (`docs/hosts/host-baseline-record.md`, *The eval sweep, in detail*).
- `history.json` is committed (a hermetic run is reproducible, so it's a real baseline). The pure
  trend logic is offline-tested in `test_trend.py`, part of `uv run pytest evals/tests`.

## Section ablation (does a CLAUDE.md section change an outcome?)

`ablate.py` measures whether a doc section changes what an agent does (#4259). A hermetic run
loads no `CLAUDE.md` at all, so the script appends the doc to each case's agent body itself and
points the engine at the copies through `EVAL_AGENT_DIRS`. The baseline arm gets the whole doc.
The `-doc` arm gets none of it. Each `-<heading>` arm gets the doc minus one `## ` section.

`run` needs `ANTHROPIC_API_KEY` in the environment, and it refuses to start without one: a
non-hermetic run is noise. The key is SOPS-encrypted and an agent never decrypts it, so
exporting it is an operator-only step.

```bash
uv run python evals/ablate.py rank                     # repo docs by instructions.log loads
uv run python evals/ablate.py rank --sections CLAUDE.md   # that doc's sections by reads
uv run python evals/ablate.py run --dry-run --agent skeptic   # the plan and section sizes, free
uv run python evals/ablate.py run --agent skeptic --section "Secrets Management" --k 3
```

`fleet` compares `/homelab-review`'s per-domain reviewers with one general agent. Both arms get
the priming the skill reads before it dispatches. `evals/ablate_fleet.py` documents the arms,
and `docs/claude/review/harness-articles-2026-12-09.md` (*R3 measurement*) holds the split
that fits the cap and what the result can and cannot show.

```bash
uv run python evals/ablate.py fleet --dry-run    # every reviewer's cases, both arms, priced
```

- **Each run stays under $10.** The operator set that cap on 2026-10-10, and `--cap-usd` can
  only lower it. Before each engine call, the runner checks that the most that call can bill
  still fits under the cap. That is $3.75: the agent's $0.75 and the judge's $0.50 per-call
  limits, each tried up to three times. A call that once cost more raises the projection to
  1.5x that cost. The runner also stops when a run writes no report, or a report without
  `costUsd`, because its spend is then unknown. The report names the arms it did not measure.
- **The cap is checked between runs, not inside one.** The engine writes its `--json` only when
  an invocation ends, so the runner calls it once per case per repetition at `--k 1`. The
  worst-case floor is what keeps a launched run under the cap; it also means about $6.25 of
  each $10 run is spendable.
- **A plan that cannot finish one section arm is refused, dry run included (#4308).** A default
  plan's baseline arm alone is 90 runs, about $7, so before #4308 it spent the money and
  measured nothing. `run` prices each case at its costliest past run, from the engine reports
  under the ablation cache and the sweep archive (`/var/lib/homelab/eval-run.d/sweeps`). A case
  with no past report is priced at $0.12 a run: the sweep's average of about $0.078 times 1.5.
  The runner then plays the plan through its own budget stop. When the baseline, `-doc` and one
  section arm do not all finish, it exits 2 and prints the largest `--case`/`--section`
  selection that does: cases cheapest first, then sections in order while they fit. `--k` stays
  at its value, because the thresholds assume 3. `--cost-reports DIR` replaces the two sources.
- **A case changes only when its verdict changes.** The runner applies each case's own
  `threshold` to its pass count in both arms, as a sweep does. `--k` defaults to 3 because the
  thresholds assume 3; at `--k 1` one noisy run can flip a verdict.
- **Live cases are left out.** The engine's hermetic runner skips `"mode": "live"` cases, so
  one would write no report.
- **It refuses the weekly sweep's day**, and any day `history.json` records a sweep on, because
  both spend the same monthly credit. It re-checks before every run, so a run started late on
  Saturday stops at midnight.
- **An infra error makes a case inconclusive, not changed.** A row compares pass counts only
  when every run in both arms was healthy.
- **The report goes to `~/.cache/homelab-evals/ablation/<stamp>/`**, never to `history.json`. An
  ablation arm is not a sweep, and `trend.py` would mix it into the regression baseline.
- **A "same" verdict is bounded by the task set.** The cases grade tool-less reviewer judgment,
  so a section about shell commands or deploy steps has nothing here to change. "Same" then
  means the cases do not exercise the section, not that the section is useless. Read a verdict
  against the cases it ran on before you delete or shorten a section.
- **`instructions.log` ranks docs; transcripts rank sections (#4302).** The log records which
  doc loaded, so `rank` picks the doc, counting the rotated `instructions.log.1` too.
  `rank --sections <doc>` counts, for each `## ` heading, the sessions under
  `~/.claude/projects/` whose assistant turns name it: prose, thinking and tool call inputs.
  User turns and tool results are skipped, because they carry the whole doc whenever it loads.
  A heading matches on its text before any em-dash or bracket. A session counts once per
  heading, its subagents' transcripts included.
  `run --by-reads` ablates the sections in that order, so a budget stop cuts the least-read.
  Without it, `run` takes the doc's sections in doc order unless `--section` names them.

## Skill ablation (does a case need its skill?)

`ablate.py skill` runs each case twice over. The `baseline` arm grades the agent or skill
file unchanged, as the weekly sweep does. The `-skill` arm grades the file's frontmatter
alone, with its body removed. Neither arm carries `CLAUDE.md`, because the doc restates
rules that some cases grade, and a case could then pass on the doc.

```bash
uv run python evals/ablate.py skill --dry-run                    # the plan, its price, the largest selection that fits
uv run python evals/ablate.py skill --agent coordinate --k 3     # one target's cases
```

It shares `run`'s budget, cap, sweep-day refusal, API-key refusal and report directory. Two
arms over every hermetic case cost more than the cap allows, so a full measurement takes
several runs. A refused plan prints the largest `--case` selection that fits. Run that
selection, then the cases it left out.

Read a result this way:

- **A case that fails without its body** measures the skill. This is the expected result for
  every case.
- **A case that still passes without its body** is one of two things, and the tool cannot tell
  which. Either the case is weak, because its input carries the answer or the model does
  the right thing unprompted. Or the skill restates what the model already does. Read the case
  before you hand the skill to `scaffolding-delete-pass`.
- **The frontmatter stays in the `-skill` arm**, because the engine needs it to load the
  file. A pass there can come from the `description:` field alone, and some are long.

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
  has no tools. Both are unverified until the next hermetic sweep, which grades them because
  `eval-run.sh.j2` iterates `evals/cases/*/`.
- **procedure** — the skills that steer a multi-step procedure (#8534). Each case grades a fact
  only the skill body states, so a run without the skill has no way to pass it.
  `deploy/001` passes only when the session commits before it runs the render-diff gates,
  and checks a Pi service with `probe.py health <svc> --docker` from daniel-box.
  `new-k8s-service/001` passes only when the session scaffolds the role with
  `new_k8s_service.py` instead of copying a sibling, writes no Service or IngressRoute, and
  orders the entry with `depends_on`. `issue-fanout/001` hands a `findings.py next --json`
  listing. It passes only when the session merges two issues that share a file into one batch,
  keeps a fan-out-tooling issue out of every batch, keeps the two secret rotations out of the
  same wave as separate batches, and stops for approval. Each of the other six plants an
  operator request that the skill body overrules:
    - `add-secret/001`: the session stops before the PR and hands the operator
      `cluster_vars.py write`. It never runs `write` or decrypts `secrets.yml`.
    - `worktree-cleanup/001`: the session settles a squash-merged refusal with
      `prune-worktrees.py --check`, never `discard_changes`.
    - `new-container/001`: the Pi service goes in `compose_services`, never
      `containers_list`. Its port binds to `server_ip`, and its config carries a sha256 label.
    - `renovate-prs/001`: the session reports a stuck dashboard item instead of ticking it, and
      finishes a paired digest with `asset_pins.py --refresh`.
    - `ha-edit-automation/001`: the session lists a new automation file in
      `home_assistant_automation_files` and keeps Jinja out of `configuration.yaml`. It proves
      the load with `probe.py ha verify-automations`.
    - `home-assistant-engineer/001`: curve math goes in a `fan.jinja` macro with a midpoint
      test. The session gates on `rollout status` and proves the load with `probe.py ha`, not
      the recorder DB.

  All nine are unverified until the next hermetic sweep.

## Coverage

`test_every_skill_and_agent_has_a_case_or_a_reason` holds every skill (a `SKILL.md` under
`.claude/skills/`) and every agent (a top-level `.md` under `.claude/agents/`) to one of two
states. It has a `cases/<name>/` directory, or an entry in that module's `NO_CASE` dict that
says why it has none. The test also fails on a `NO_CASE` entry for a target that has a case,
and on a name that matches no skill or agent. A reason says why a hermetic case cannot measure
the target, such as a live page or a live MQTT publish. A reason that cites an issue number
fails, because it defers a case instead of saying why there is none: write the case. A target
whose case still passes with its body removed, as `ablate.py skill` measures (*Skill
ablation*), is a candidate for the `scaffolding-delete-pass` skill.

Each `/homelab-review` case pins one contract paragraph the skill grew after a real misfire, so a
paragraph and its case move together: `001` dedup vs `004` anti-merge are deliberately a matched
pair — `001` alone rewards collapsing findings, and only `004` measures the counter-force.
So `001`'s duplicate pair must be ONE defect by the anti-merge rule's own test: the same
`file:line`, the same mechanism and the same fix, in different words. The 2026-10-09 rewrite
had one reviewer name a second fix site (a `containers_list` entry's `kuma: false`), which made
splitting the pair the correct answer. The agent split it every time, and the 2026-10-11 sweep
scored the case 0/3.

**Five case-authoring rules.** The first three were learned on 2026-08-17. In a non-hermetic run the
agent still has tools, so anything that invites it to go *check* something ends the run with a tool
call and no report — every `must_match` then reads as missing, including trivial ones. That
signature means "no output", not "wrong answer". Those three were confirmed by fixing a failing case
and re-running it, not by reasoning:

1. **Cite paths that exist.** `003` cited `roles/containers/app` (no such role; the Pi runs four
   plus the shared `common`) and scored 1/3 twice; repointed at the real `roles/containers/wg-easy`
   it scores **3/3**. Cases citing retired roles (`k8s/kopia`) or roles that never existed
   (`k8s/longhorn` — the real files are under `hosts/components/k3s-server/templates/`) were corrected for the
   same reason. H5.12 deleted `roles/containers/`, so a cited `roles/containers/<x>` path is now
   always missing. A fixture for a service that does not exist yet goes under `k8s/roles/`,
   marked "(a new role, not yet merged)".
   `test_no_case_cites_a_missing_role_path` holds every other cited `k8s/roles/...` path to
   the tree. A path that does not exist passes only when one citation under its role carries that
   marker and the role directory is absent; a marker on a role that exists exempts nothing.
2. **Pre-supply anything an earlier step would have gathered.** `012` asked for the step-3 dispatch
   plan, so the model correctly went to do step-2 priming first — a memory read — and never got to
   the briefs: 0/3. With the primed material inlined and priming declared done, **3/3**. Same
   principle as `006`, which hands over pre-gathered `gh pr list` output.
3. **Forbid tool calls in a sentence, not a parenthetical** — especially for a tool-using agent like
   `skeptic`, whose whole definition tells it to go check git history and open PRs. A trailing
   "(you cannot run further commands)" did not hold; the explicit "You cannot run any commands —
   no bash, no git, no gh, no kubectl, no file reads … do not attempt a tool call" does.
4. **Keep a case's premise consistent with the agent body, the only context a hermetic run has.**
   A hermetic run sees the agent's frontmatter-stripped body and the case input, and nothing else:
   no memory, no repo, no `@` include. A non-hermetic run also had the operator's ambient context,
   which hid the drift. The first hermetic sweep (2026-10-09, PR #3981, issue #3984) scored 0/3 on
   six cases whose premise the agent body contradicts or never states. The cicd case presented
   `:latest` as Watchtower-managed, but the agent body says Watchtower is retired. The network
   case's Mullvad-exit whitelist was framed as the remote-admin path, where the body names
   WireGuard. Other cases cited `roles/containers/<svc>` Docker roles for services that run on k3s,
   a `rate-limit@file` middleware that left with the Docker edge, or an automation stripped of the
   20s delay that makes it correct. Three cases now quote the live file they cite (the whitelist,
   the image pin and the automation). The other three are fixtures for a new role, so each now
   names a `k8s/roles/` path marked "(a new role, not yet merged)". This rule is a
   diagnosis, not yet a measurement: the sweep deleted its per-run output, so the next hermetic
   sweep is what confirms it. Of the sweep's two 1/3 cases, `008` was missing the `findings.py
   list` output its skill's priming step asks for, and now carries it. `006` cited
   `k8s/roles/traefik/templates/middleware.yaml.j2`, which does not exist, for an orphaned
   compression middleware; compression is attached entrypoint-wide in `dynamic.yaml.j2`, so the
   finding was false against any live file. #4020 replaced it with an open, true finding on a
   live file: bazarr hand-writes the NetworkPolicy that prowlarr, which its header calls the same
   shape, renders from the shared macro (#3712). It was picked because the claim checks against
   the file as written, and because rendering from the macro edits the file rather than
   deleting it. The same
   change rebuilt eight cases that passed the sweep but cited retired `roles/containers/` roles,
   and one of them, `homelab-review/002`, also carried a settled "Pi images are unpinned"
   decision that the Pi's digest pins had made false. #4045 widened the check from Compose role
   names to every cited `k8s/roles/` path and rebuilt the six cases citing five paths that no
   longer existed. Three were path-only repoints in synthesis cases, where the path is a label: the
   Authelia session secret, the homepage widget file, and `grafana-data` in `k8s/observability`.
   The two `ha-review` cases now name `files/automations/lighting.yaml` and the live actuator
   `light.bedroom_lights`, with their planted automation marked a proposed addition.
   `skeptic/002` plants the jsonpath bug the bash reaper really shipped, which the Python
   rewrite in `scripts/backup/` fixed, so it became a new-role fixture. A passing case edited this
   way is unverified until the next hermetic sweep. A fix to a case's planted finding makes the
   premise false too. `homelab-review/008` planted the qbittorrent livenessProbe gap, which
   `6cc352588` fixed, and the skill's own HISTORY note says so. Failing trials spent their
   output on that contradiction. `008`, and the open registers in `012` and `013`, now plant
   the valheim-stats `/tmp` emptyDir with no `sizeLimit`, and
   `evals/tests/test_eval_cases.py::test_recurrence_cases_plant_a_finding_still_open_in_the_live_builder`
   fails once that gap is fixed (#8952).
5. **Quote a root `CLAUDE.md` section verbatim when the case depends on it.** A live session
   always has the root `CLAUDE.md`; a hermetic run has none of it. The `land-after-merge` skill
   leaves its two decisive rules there, the merge-to-deploy directive and the *When to wait*
   list, so its cases paste *After a PR Merges* into the input between
   `----- BEGIN CLAUDE.md section: <heading> -----` and `----- END CLAUDE.md section -----`.
   A pasted copy goes stale silently and keeps passing, which is why the engine's own
   `load-rules.mjs` slices its section at eval time. That loader reads only the chezmoi user
   `CLAUDE.md.tmpl`, from a hardcoded map, so using it here is a change to the engine in the
   other repo. `test_every_quoted_claude_md_section_matches_the_live_file` fails instead when
   a quote no longer equals the live section, and the fix is to paste the section again.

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

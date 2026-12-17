# What two Claude Code harness articles mean for this repo (2026-12-09)

Sources:

- [How Claude Code works in large codebases](https://claude.com/resources/articles/how-claude-code-works-in-large-codebases-best-practices-and-where-to-start), 2026-05-14. Called "the codebase article" below.
- [Anthropic's article on removing harness scaffolding](https://claude.dev/blog/unhobbling-agent-harnesses/), 2026-12-08. Called "the harness article" below.

Both articles were read in full. The operator's memory notes `operator-pillars-and-tooling-preference` and `prior-rulings-inform-not-decide` shaped the sorting. Prior rulings were weighed as inputs: where an article contradicts one, the item is in *Operator re-decides* rather than dropped.

## Summary

The repo already does most of what the articles recommend. Four items are worth applying. Three items contradict an earlier operator ruling and need a fresh decision. Eight recommendations do not fit a single-operator homelab.

The largest gain is item **A1**: `/doctor prompt-audit`, which ships in Claude Code 2.1.332, audits CLAUDE.md, rules, skills and agents against the harness article's guidance. Folding it into `scaffolding-delete-pass` turns that skill's manual checklist into a tool run.

**Privilege-sensitive** marks an item that changes settings, a plugin, a hook, a guard, a permission or an autonomous-role contract.

## Worth applying

| # | Change | Files | Gain | Net complexity | Privilege |
|---|---|---|---|---|---|
| A1 | Run `/doctor prompt-audit` in this repo. Make it step 1 of `scaffolding-delete-pass` and delete the checklist steps it covers. Apply its proposals as one PR per repo (this repo and chezmoi), each finding accepted or declined in the PR body. The audit's main target is the four long procedural skills: `issue-fanout` (721 lines), `homelab-review` (434), `renovate-prs` (371) and `coordinate` (351). Sort each skill's steps into two kinds. A step whose order or completeness matters moves into a tool (`fanout.py`, `land.sh`). A judgment step shrinks to its goal and completion criteria. | `~/.claude/skills/scaffolding-delete-pass/SKILL.md` (chezmoi), then whatever the audit names | The harness article measured stale prompt patterns at about 23% of cost per task. The four skills load in full whenever they fire. | Negative. A1 removes prose and adds no tool. | Per proposal. Any proposal that touches a hook or a guard is flagged when it is presented. |
| A2 | Replace the tool-call budget in subagent briefs (`<5 / 5 / ~10 / up to 15, hard stop ~20`) with the time budget the skill already describes. | `~/.claude/skills/orchestrating-subagents/SKILL.md:36` (chezmoi) | The harness article showed that a small budget shown as a countdown cut the resolved rate from 100% to 41%, with nothing enforcing the limit. The time budget at lines 68-80 already carries pacing. | About -1 line. | No |
| A3 | Give unattended runs a place to report harness problems: a missing file, a credential that fails, a tool that fails silently. Triage gets an optional `harness_problems` array in its result schema. A Renovate summary marks each problem with a `HARNESS-PROBLEM:` line, which the run record keeps. `claude_weekly_summary.py` lists both. A fan-out batch files such a problem with `findings.py open`. | `hosts/components/claude-code/files/claude_triage_session.py`, `hosts/components/renovate-agent/files/agent_logic.py`, `scripts/dev/fanout_lib/brief.py`, `hosts/components/claude-code/files/claude_weekly_summary.py`, the two prompts, their tests | The harness article recommends this for every unattended harness. No such field existed: the triage schema covers the diagnosis only, and the Renovate `result` field records the outcome. A batch that works around a broken tool leaves no trace. | About +2 fields and +1 summary section. It removes nothing. | Yes: it changes the `claude-triage@` and `renovate-agent` autonomous-role contracts (prompt and schema only, no new rights). |
| A4 | Enable the `pyright-lsp` plugin and install `pyright-langserver` (`uv tool install pyright==<the version pyproject pins>`) on daniel-box, daniel-server and the PC. Try it on one host before rolling it out. | `home/.chezmoitemplates/settings.base.json` (chezmoi), `hosts/components/claude-code/` package | The codebase article calls LSP "one of the highest-value investments." It returns references to a symbol, not every string match, across 1,732 Python files. The gain is unmeasured here, because the dead-name guards in `repo_guards.py` already catch most missed renames. | +1 settings line and +1 installed binary per host. It removes nothing. | Yes: it enables a plugin and adds a binary that every session runs. |

LSP is not automatic. The plugin runs `pyright-langserver --stdio` from `PATH`, and no host installs that binary through a package. The type checker exists only as `python -m pyright` inside `uv run`. *A4 pilot measurement* below records the one-week trial.

## Operator re-decides

Each of these contradicts an earlier ruling. The ruling and its evidence sit beside the article's evidence.

| # | Earlier ruling | Article's evidence | Proposal |
|---|---|---|---|
| R1 | User `CLAUDE.md` and `~/.claude/rules/comments.md`: "The default is no implementation comment." The neighbour check in that file covers only per-language doc-comment mandates. | The harness article uses this exact rule as its example of a fixed rule. Claude Code replaced "avoid comments by default" with "match the surrounding code's comment density, naming, and idiom." | Either keep the rule as a deliberate house style, or extend the neighbour clause to implementation comments. The rule already states when a comment is warranted, which is the context the harness article asks for. Recommendation: keep it. This repo's own style is sparse comments, so matching the neighbours gives the same result here. |
| R2 | User `CLAUDE.md:140` and `orchestrating-subagents:11-17`: delegate any search that takes 3+ exploratory calls. The evidence is a countable trigger chosen because the judgment version did not fire: 710 inline calls to 19 delegations across five sessions. | The harness article measured mandatory delegation at +55% cost per task with no accuracy gain, and reports that Opus 5 delegates unprompted. | The two measurements differ. The repo's evidence measures main-context hygiene, and the article's measures per-task cost on short lookups. Recommendation: re-measure the inline-to-delegation ratio on Opus 5.5 sessions from OTEL before changing anything. If judgment fires now, drop the countable trigger and keep the reason. |
| R3 | `homelab-review` dispatches a fixed reviewer per domain (`.claude/agents/homelab-*-reviewer.md`) and one `skeptic` per High/Medium finding. Each reviewer is primed with its domain's settled decisions to stop re-flagging. | The harness article: avoid fixed sub-agent roles; one agent using skills often beat a team of specialists. An intermediate reviewer raised cost by 89% with no accuracy gain. | Measure, do not delete. Run `evals/ablate.py` against one general agent with the same priming files, and compare confirmed findings and cost. The skeptic step verifies other agents' findings, not the agent's own work, so it is closer to the article's final check than to its intermediate reviewer. File the measurement as a finding. |

## Already done

| Recommendation | Where |
|---|---|
| Lean root CLAUDE.md, local conventions in nested files | Root `CLAUDE.md` is 190 lines of pointers and traps. There are 112 nested `CLAUDE.md` files. `.claude/hooks/inject-nested-docs.py` delivers them to Bash calls too, which Claude Code itself does not do. |
| Codebase map | The `CLAUDE.md` table *Where to Look* and the generated `docs/reference/`. |
| Scope tests to the change | `scripts/dev/affected_lib/table.py:select`, `.claude/hooks/block-batch-full-suite.py`, and fan-out batches that run named test paths. |
| Hooks for deterministic rules, not prompts | prek, `block-protected-*`, `block-footguns`, `~/.claude/hooks/stop-checks.py` (regex-checkable CLAUDE.md rules). |
| Start hook loads context | `.claude/hooks/session-health.py`, `~/.claude/hooks/session-context.sh`. |
| Expertise in skills and path-scoped rules, not CLAUDE.md | 15 repo skills. Every file in `.claude/rules/` carries `paths:`. |
| Split exploration from editing | `orchestrating-subagents`, the Explore agent. |
| MCP for internal tools | `homelab-ui`, `gitguardian`. |
| Agentic search, no RAG index | No index exists. |
| Config review every 3-6 months and after a model change | `scaffolding-delete-pass`. Its last pass was `c2f88621e` on 2026-09-26, which cut the CLAUDE.md prose and HA skills that Opus 5.5 no longer needs. That is within the cadence. Also `changelog-watch` and `homelab-docs-freshness-reviewer`. |
| No verification rituals | No double-check instruction exists. User `CLAUDE.md:88` forbids a self-review subagent. |
| Final check, not an intermediate reviewer | The fan-out review phase runs once per finished batch. |
| No scripted reasoning or think tools | No match. |
| No emphasis boosters | 0 phrase boosters such as `be careful`, `make sure` or `it is critical`. Capitalised MUST/NEVER appear at most 3 times per file. Bold spans in `CLAUDE.md` label each section's lead claim for skimming; they are not effort signals. |
| Control effort with the effort parameter | `effortLevel: medium` in user settings. Fan-out sizing passes `--effort` (`scripts/dev/fanout_lib/launch.py:42`). |
| Show real time limits | `orchestrating-subagents:68-80` (time budget in briefs), `cc-wait --budget`. |
| Hard limits only as backstops | `--max-budget-usd` is documented as "a runaway bound, not a forecast" (`scripts/dev/fanout_lib/sizing.py:29`). |
| Keep rules with their context | Rules carry **Why** lines, `file:line` citations and `# DECIDED:` markers. |
| Test whether a component still helps | `evals/ablate.py` (`59327d0de`, which measures whether each eval case needs its skill). |
| Plugins so setups are not tribal | chezmoi distributes the user config to every host. The `daniel-tools` marketplace holds the custom plugins. |
| Ownership and governance (the codebase article's items 30-35) | One operator owns everything. Protected paths and `claude-guardrail-audit` cover the governance concern. |

## Not worth it here

| Recommendation | Why not |
|---|---|
| Start Claude in a subdirectory | Each session works in a full worktree. Nested `CLAUDE.md` files and the inject hook already scope the context. |
| `permissions.deny` on generated files | Sessions look up what runs where in the generated pages under `docs/reference/`, so hiding them removes the answer. `.gitignore` already keeps build output out of `rg`. |
| Path-scoped skills | The skills here trigger on a task, not a path. `ha-edit-automation` must fire on a request made before any file is touched, and path scoping would stop that. The skill listing costs about 15 lines. Whether 2.1.332 honours `paths:` on a skill was not verified. |
| A Stop hook that proposes CLAUDE.md updates | It adds a model call at every stop, multiplied by the session count. `memory-upkeep`, `fact_status.py` and the docs-freshness reviewer already route stale instructions to a fix. |
| Replace fan-out and findings with general tools (git plus a shared database) | The harness article keeps narrow tools that enforce a boundary. `fanout.py` and `findings.py` enforce claims, one worktree per batch and serial landing, which are boundaries. |
| Split long builds into sprints | Not used here. |
| `/claude-api harness-audit` | The installed Claude Code does not include it, so it could not be read or run. Revisit when it ships. Item A3 covers its one stated recommendation. |
| Rollout governance for many engineers | Single operator. |

## What the operator decided (2026-12-09)

- **A1** approved: run the prompt audit, add it to `scaffolding-delete-pass`, and apply its proposals.
- **A2** approved: [DanielH2018/dotfiles#1507](https://github.com/DanielH2018/dotfiles/pull/1507).
- **A3** approved: the `harness_problems` field for triage and Renovate, and the fan-out brief's line, in the PR that lands this page.
- **A4** declined as a rollout. A one-week pilot on daniel-box ran from 2026-12-10 and ended in a decision to remove it: see *A4 pilot measurement*.
- **R1** kept as house style.
- **R2** filed as [DanielH2018/dotfiles#1506](https://github.com/DanielH2018/dotfiles/issues/1506): measure before changing.
- **R3** filed as [DanielH2018/server#11651](https://github.com/DanielH2018/server/issues/11651): ablate before changing.

## A4 pilot measurement (2026-12-17)

The dotfiles repo enabled the `pyright-lsp` plugin on daniel-box alone on 2026-12-10, through a wrapper that runs the checkout's own `.venv` copy of `pyright-langserver`. [#11663](https://github.com/DanielH2018/server/issues/11663) set the rule: keep the plugin if memory is modest and late `pyright` failures or search calls improved, and remove it if memory is high or nothing moved. Nothing moved, so the decision is to remove the plugin. The settings line and the wrapper live in the dotfiles repo. [DanielH2018/dotfiles#1535](https://github.com/DanielH2018/dotfiles/issues/1535) is filed to delete them, and the plugin stays enabled on daniel-box until that issue's change lands.

The week before is 2026-12-03 to 2026-12-10, and the week after is 2026-12-10 to 2026-12-17.

| Measurement | Week before | Week after | Reading |
|---|---|---|---|
| LSP tool calls on daniel-box (OTEL) | none | 2, in 1 session on 2026-12-10 | Sessions did not use it. The LSP tool is deferred, so a session has to load it before it can call it. |
| Bash `grep`/`rg` calls per session-day, daniel-box | 8.8 (529 / 60) | 10.0 (1862 / 187) | Up about 10% |
| Bash `grep`/`rg` calls per session-day, daniel-server (control) | 12.2 (4139 / 338) | 13.2 (7049 / 534) | Up about 8%: the same movement, so no LSP effect |
| PRs whose CI `hooks` job failed on the `pyright` hook, daniel-box | 0 of 3 | 0 of 40 | No base rate to improve on |
| The same, every PR in the window | 2 of 506, one daniel-server branch | 0 of 448 | |
| `fleet` memory peak, daniel-box (`claude_cgroup_memory_current_bytes`) | 17.9 GB | 16.4 GB | Down, against a 20 GiB `MemoryHigh` |
| `memory.events` `high` increase, daniel-box / daniel-server | 2.97 M / 0.017 M | 7.72 M / 0.28 M | Up on both hosts, more on the control, so not the plugin |

The per-session language server cost two amounts. With diagnostics only, after a session's first Python edit, it held 230-280 MiB. After one workspace query indexed the repo, its node process reached 1.4 GiB (`VmHWM` 1416444 kB). Spreading the plugin would cost the second amount for each session that queries. Three such sessions at the daniel-box peak would reach `MemoryHigh`.

The `pyright` hook rarely fails in CI because `scripts/dev/repo_guards.py` already runs `pyright` over a branch's changed files before `gh pr create`. The language server's diagnostics repeat that gate at edit time.

Three limits bound these numbers:

- OTEL has gaps on both hosts. daniel-server reports no tool calls on 2026-12-06 to 12-09 and 12-14 to 12-16. daniel-box's week before is mostly 2026-12-04. The ratios above are per session-day for that reason, not weekly totals.
- A PR counts for a host when an OTEL `gh pr create` call on that host names its branch. Most PRs carry no such record and count only in the all-PR row.
- The workspace-query memory figure comes from one session on this repo, measured by hand. Nothing in the pilot week ran a query that large.

## R3 measurement

### The skeptic's refutation rate (2026-12-11)

The dated `review-*-state` ledgers in the memory store record each run's skeptic verdicts. Twenty of them carry counts.

| Runs | What the skeptics ruled on | Refuted | Downgraded | Confirmed or split |
|---|---|---|---|---|
| 13 runs, 2026-08-15 to 2026-08-31 | 189 High/Medium findings | 31 (16%) | not recorded | 158 |
| 7 runs, 2026-09-04 to 2026-11-20 | 67 rulings | 14 (21%) | 19 (28%) | 34 |
| 6 runs whose ledger counts fix verdicts | 66 proposed fixes | 28 refuted or unsafe (42%) | | 38 |

The skeptic step changes about one finding in six and about half of the rulings since 2026-09. It refutes or corrects two fixes in five. The fix rate is the stronger evidence: in the 2026-08-24b run, 8 of 10 proposed fixes were unsafe while every High finding held. The rate says the step changes outcomes. It does not say each change was right: while the `skeptic` eval suite was being built, one skeptic run returned a refutation that cited line numbers the file did not have.

The skeptic verifies other agents' findings and their fixes. It stays out of the fleet ablation below.

### The fleet against one primed agent

`uv run python evals/ablate.py fleet` runs each `/homelab-review` reviewer's eval cases in two arms. `baseline` is the reviewer's own agent file. `single` is one general reviewer in its place. Both arms get the same priming that step 2 of the skill reads: the standing list, the newest two dated ledgers, `accepted-designs.md` and the backlog's settled findings. `evals/ablate_fleet.py` builds both arms. The report prints the cases whose outcome differs between the arms, and each arm's total passes and cost. The `*-accepted` cases measure re-flags of settled decisions. The other cases measure whether a planted defect is found.

Four limits bound what the result can show:

- The hermetic cases give the agent a snippet and no tools, so the run measures judgement on that snippet, not how widely a reviewer investigates.
- `homelab-docs-freshness-reviewer` has no eval cases, so the run cannot measure it.
- The single arm runs every case on opus. Its cost total includes the price of moving the sonnet reviewers' cases to opus.
- The single arm pins `effort: medium`, the effort `security-review`, `homelab-backup-observability-reviewer` and `homelab-cicd-reviewer` pin, so effort does not confound the cost comparison against those three. The other reviewers' agent files leave effort unset.

The run needs `ANTHROPIC_API_KEY`, which only the operator exports. The whole plan is 11 cases, 2 arms and k=3, which is 66 runs, and it does not fit the $10 cap. Split it by reviewer into two runs, neither on the sweep's day:

```bash
uv run python evals/ablate.py fleet --agent homelab-backup-observability-reviewer --agent homelab-cicd-reviewer --agent homelab-container-reviewer
uv run python evals/ablate.py fleet --agent homelab-network-diagnostician --agent security-review
```

The priming adds about 120 KB to every run. The plan is priced from past reports of runs that carried no priming, so the estimate is low. The runner stops at the cap whatever the estimate says, and each run's reports price the next plan. The engine caps each agent call at $0.75. A primed call that costs more comes back unhealthy, and the summary marks its case inconclusive. To see the per-run cost before spending the rest, run one case at `--k 1` first.

#### Result (2026-12-17)

The operator ran both halves on 2026-12-17 ([#11928](https://github.com/DanielH2018/server/issues/11928)), at k=3. The reports are `report.json` under `~/.cache/homelab-evals/ablation/20261217T211331Z/` and `20261217T214146Z/` on daniel-box. Passes are out of healthy runs.

| Run | Reviewers | Fleet (`baseline`) | Single primed agent (`single`) | Case that changed |
|---|---|---|---|---|
| 1 | backup-observability, cicd, container | 20/21 for $2.36 | 19/21 for $2.51 | `backup-observability/002-wan-gate-no-for`: fleet 2/3, single 1/3 |
| 2 | network-diagnostician, security-review | 12/12 for $1.12 | 9/12 for $1.73 | `network-diagnostician/002-crowdsec-mullvad-whitelist`: fleet 3/3, single 0/3 |
| Total | all five | 32/33 for $3.48 | 28/33 for $4.24 | |

The two runs spent $7.73 in all. No other case differed between the arms.

The fleet is both more accurate and cheaper. The result does not support the proposal in #11651 to collapse the reviewers into one primed agent. The limits above still bound it: the cases are hermetic snippets, `homelab-docs-freshness-reviewer` is unmeasured, and the single arm runs on opus. Two cases carry the whole accuracy gap, so the result is evidence against collapsing, not a measure of how much better the fleet is.

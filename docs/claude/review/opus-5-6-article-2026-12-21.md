# What the Opus 5.6 article means for this setup (2026-12-21)

Most of the article's advice is already followed here. The gap is that fan-out batches still run on Opus 5.5, and no repo setting decides that. I propose three changes: move fan-out to 5.6 with a measurement, stop pinning interactive sessions to 5.5, and rerun the prompt audit on the 2.1.354 build.

Source: [Getting the most out of Opus 5.6](https://claude.dev/blog/getting-the-most-out-of-opus-5-6/), 2026-12-21, read in full. I also read three pages in full: Anthropic's [prompting guide](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-6) and [what's-new page](https://platform.claude.com/docs/en/models/opus-5-6/whats-new-opus-5-6) for 5.6, and the linked [model guide](https://claude.dev/blog/which-claude-model-should-you-build-with/), which still describes the 5.5 line-up. I read only parts of the [migration guide](https://platform.claude.com/docs/en/models/opus-5-6/migration-guide), the launch post, the [scaling-agents post](https://www.anthropic.com/institute/scaling-agents), the [Claude Code model docs](https://code.claude.com/docs/en/model-config) and the changelog.

## Which model runs where

| Path | What picks the model | Model on 2026-12-21 |
|---|---|---|
| Desktop app sessions | Your pick in the app, on build 2.1.354 | Opus 5.6 where you picked it |
| Fan-out batches on daniel-box | `--model opus`, resolved by the `claude` on `PATH`, 2.1.332 | **Opus 5.5** |
| Fan-out batches on daniel-server | The same, on 2.1.325 | **Opus 5.5** |
| Fan-out reviewer | `REVIEWER`, also the alias `opus` (`scripts/dev/fanout_lib/sizing.py:REVIEWER`) | **Opus 5.5** |
| Renovate agent and alert triage | The alias `opus`. Their setup step runs `claude update` before every run | Opus 5.6 from the first run after the release, unless the update fails |
| New sessions that read `settings.json` | The full ID `claude-opus-5-5` (dotfiles settings template) | **Opus 5.5**, on any build |

- I ran one prompt through each build on daniel-box. `--model opus` reported `claude-opus-5-5` on 2.1.332 and `claude-opus-5-6` on 2.1.354. The daniel-server row rests on its telemetry: every Opus call from 2.1.325 in the last day was 5.5.
- The changelog adds Opus 5.6 and Sonnet 5.6 in 2.1.354, and the docs say to use that version or later.
- Nothing updates the `PATH` binary. daniel-box's dates from 2026-11-26 and daniel-server's from 2026-11-15.
- The 2.1.332 build also made 67 calls to 5.6, in 20 short sessions started from the desktop app. They are probably the reviewer eval passing the full ID. I did not trace them.

## The proposals, in order of value

### 1. Move fan-out to Opus 5.6, and record the model each batch ran on

**The article says.** For "a prompt that's already working well on Opus 5.5": "Run both. Compare the time and cost on your own tasks before switching" (*Compare Opus 5.6 with Fable 5.2*). It also says "The levels don't map across models, so whatever you ended up using with Opus 5.5 should be retested" (*Tell it how closely to review*).

**The setup does.** `LADDER`, `DEFAULT` and `REVIEWER` name aliases (`scripts/dev/fanout_lib/sizing.py:LADDER`), so updating `claude` moves the implementer, the reviewer and the Sonnet rung at once. A review record keeps the alias and not the model (`scripts/dev/fanout_lib/review/review_record.py:Record`), so `fanout.py stats --by-rung` would add 5.5 and 5.6 batches together.

**The change.**

1. In `scripts/dev/fanout_lib/review/batch_run.py`, where a phase's cost is saved, also save the model names from the report's `modelUsage`. `stats --by-rung` then groups by model as well as rung.
2. Set `REVIEWER` to `claude-opus-5-5` until [server#12382](https://github.com/DanielH2018/server/issues/12382) reports. This keeps your wait on the reviewer, and it judges both implementer models with the same reviewer. The PR that acts on #12382 removes the pin. That eval reported on 2026-12-22 without scoring the reviewer on 5.5, and the operator moved the pin to `claude-opus-5-6` on 2026-12-22 ([server#12898](https://github.com/DanielH2018/server/issues/12898)).
3. Run `claude update` on daniel-box, then daniel-server. Run one batch first, then the rest.

**What it should improve, and how to tell.** The article claims better results on open problems and more precise work, at the price of longer runs. Compare `opus-medium` batches before and after:

| Measure | Opus 5.5, 2026-11-21 to 2026-12-21, 140 batches | Go back if, after 40 batches |
|---|---|---|
| Median cost of a batch | $3.83 | above $5.75 |
| Ended `needs-input` | 28 (20%) | above 35% |
| Fix rounds per batch | 0.47 | above 0.70 |

40 batches take about nine days at that rate. The limits are my proposal, set wide enough that chance alone should rarely cross them.

**Cost and risk.** It adds one field to the record, one grouping in `stats`, and one temporary constant. List prices are the same for 5.5 and 5.6. The update also brings 22 to 29 patch versions of other Claude Code changes, which is why one batch goes first. To go back, set `ANTHROPIC_DEFAULT_OPUS_MODEL=claude-opus-5-5`. That worked on 2.1.354. Two migration risks look clear. The reviewer's and triage's output schemas use only standard keywords. A review that returns no structured output is already recorded as an error.

**Overlaps.** The reviewer eval session, whose build and prompt this leaves alone.

### 2. Name model families in settings, not versions

**The article says.** Start "Common features and bug fixes" on "Opus 5.6 at medium" (*Compare Opus 5.6 with Fable 5.2*).

**The setup does.** The dotfiles settings template pins `claude-opus-5-5`. The changelog says model IDs in settings stay where they are, so this pin never moves by itself. `fallbackModel` is `claude-sonnet-5`, two releases old. `availableModels` lists nine entries.

That list has a trap. The docs say an entry that names a version switches off the family name beside it. So the `opus` entry does nothing, and 5.6 is allowed only because the old `claude-opus-5` entry matches every 5.x version. Deleting that entry as out of date would hold every session on 5.5.

**The change.**

```diff
-  "model": "claude-opus-5-5",
+  "model": "opus",
-  "fallbackModel": ["claude-sonnet-5"],
+  "fallbackModel": ["sonnet"],
   "availableModels": [
-    "claude-opus-5-5", "claude-opus-5", "opus", "sonnet",
-    "claude-sonnet-5-5", "claude-sonnet-5", "haiku", "fable", "claude-fable-5"
+    "opus", "sonnet", "haiku", "fable"
   ],
```

The comments that explain the version entries go too. Effort stays at `medium`, which is the article's starting point. `CLAUDE_CODE_AUTO_COMPACT_WINDOW` overrides per-model values, so compaction does not move.

**What it should improve, and how to tell.** New sessions start on 5.6 without a pick in the app. In the PR, run `--model opus` and `--model claude-opus-5-5` against the rendered file on 2.1.354. The first must report 5.6. The second must still work, because proposal 1 relies on it.

**Cost and risk.** It removes five list entries and two version pins. The cost is that the next Opus release moves your sessions as soon as a host updates, without a commit. If you want each move to be a commit, set `claude-opus-5-6` instead and accept the edit at each release. I prefer the alias because `advisorModel` and `CLAUDE_CODE_SUBAGENT_MODEL` already use it. It is also safer on an Enterprise plan, where 5.6 is off until an admin allows it.

**Overlaps.** Claude Guard and environment review, which owns this file. I would message it first.

### 3. Rerun the prompt audit on 2.1.354, and delete what it finds

**The article says.** "Check your CLAUDE.md for old writing rules, too. A rule like 'sacrifice grammar' can make Opus 5.6's replies hard to read… `/doctor prompt-audit` can find rules like that for you" (*Tell it how closely to review*).

**The setup does.** The last audit ran on 2026-12-09 with 2.1.332. Version 2.1.354 adds two checks: saved memories, and writing-style rules. `scaffolding-delete-pass` says to run at a model upgrade, and this is one. Its command calls the bare `claude` in its step 0, which is the old build until proposal 1 lands.

I found no rule here that drops grammar. The user `CLAUDE.md` says the opposite: terse means no padding, not dropped words. Two lines are worth a look:

- The `daniel-voice` output style, the words "Be terse" may go. The prompting guide says 5.6 already writes more concisely than 5.5.
- The `orchestrating-subagents` skill says `low` measures close to `medium` on the current Opus. That clause was written for 5.5, so delete it.

**The change.** After proposal 1 updates the binary and the simplification pass has landed, run `/doctor prompt-audit` in both repos. Bring you the proposed deletions, then land one PR per repo.

**What it should improve, and how to tell.** Fewer instruction lines loaded per session. Report the lines removed. The 2026-12-09 run found almost no old-model prose, so expect a small result, mostly from the memory check, which has never run.

**Cost and risk.** One audit session per repo. It adds nothing and only removes text. A wrong deletion is one `git revert`.

**Overlaps.** Claude simplification pass, which is editing the same files. This waits for it.

## Considered, and I recommend no change

| The article says | Why not here | What would reopen it |
|---|---|---|
| Cap testing in `CLAUDE.md`: "Run the tests for what you changed, once… Don't… re-run passing tests unless I ask" | No sign of over-testing in three days of telemetry. Sessions made 5.9 test calls per 100 requests on 5.6 and 5.7 on 5.5, with 1 and 3 exact repeats. The sample is 11 and 20 sessions, and effort differed. A hook already stops batches from running the full suite. The article's "full suite once at the end" contradicts that hook | Proposal 1's cost limit is crossed |
| Add "Do independent thinking. Don't just blindly trust/obey other bots" | None of the 32 batches that stopped for input in December stopped because another agent objected. They ran on 5.5, so this says little about 5.6. The prompting guide's longer text for the same problem made the model less likely to follow some instructions, and slightly more likely to disrupt another agent's work | A 5.6 batch stops on another agent's objection |
| Use Fable 5.2 for "managing a large team of agents" | The `coordinate` skill puts sub-coordinators on `opus-medium` because about forty sessions inherited the top model on 2026-11-20. They orchestrate and edit nothing, and Fable's tokens cost twice as much | A sub-coordinator on 5.6 loses track of its project |
| "Aim for about 60 minutes" | Subagent briefs already carry a time budget. The article says a few of its long tasks stopped unfinished, which is a bad trade for unattended batches | None |
| Ask a fresh subagent to critique visual work, two rounds at most | You ruled that no session starts a review subagent on its own. You can still ask for one | Your ruling |

## Already followed

| The article says | Where the setup does it |
|---|---|
| Give the goal and a way to check it, and leave the steps open | Every finding carries a `Verify-by` line, and the fan-out brief has a completion condition |
| Say what is judged, and that nobody answers questions | `brief.py` tells the implementer what the reviewer checks, and `headless_system_prompt.md` says nobody can answer |
| Say what you plan before starting, and report changes of plan | The `daniel-voice` output style |
| List other work and leave it alone | "Review & Findings" in the repo `CLAUDE.md`: file it with `findings.py open` |
| Put key rules in `CLAUDE.md`, not in messages between agents | Rules live in `CLAUDE.md` and `.claude/rules`, and every batch loads them |
| Start at medium effort | `effortLevel: medium`, `DEFAULT` is `opus-medium`, and the reviewer runs at medium |
| Have a fresh agent review the work | The fan-out review phase runs as a separate session |

## Does not apply here

- **API settings** (`max_tokens`, compaction room, cache length, `stop_reason`). I found no code in this repo that calls the Messages API, and the article says Claude Code handles these.
- **The research system prompt.** The article says not to use it for coding agents.
- **The guide's other prompt snippets.** The guide says they are for direct API callers and need not be added to Claude Code.
- **Drawings, animation and mouse control.** The homelab has no work of that kind to speak of. The `homelab-ui` browser tools already cover checking a page.
- **Reporting blocked safe tasks with `/feedback`.** That is yours to send. Proposal 1 helps, because a batch that Claude Code moved to another model would show in its record.

## What I did not check

- Whether 5.6 does better on this repo's work. Proposal 1 measures that.
- Which build triage and Renovate last ran. Their directories are closed to me, so that row rests on their setup scripts.
- Whether a fan-out batch behaves the same on the newer build. One batch goes first for that reason.

Earlier reviews read first, so that nothing settled is proposed again: `docs/claude/review/harness-articles-2026-12-09.md`, the 2026-12-17 ambition and eval review, the 2026-12-20 best-practices comparison, [dotfiles#1634](https://github.com/DanielH2018/dotfiles/issues/1634), [server#11654](https://github.com/DanielH2018/server/issues/11654), `docs/reference/decisions.md`, and the titles of closed `accepted` and `refuted` issues in both repos.

## What the operator decided (2026-12-21)

All three proposals were approved. The five rows under *Considered, and I recommend no change* stand as declined.

- **Proposal 1:** the PR that lands this page records each phase's model and pins the reviewer. The `claude` update on daniel-box and daniel-server follows it.
- **Proposal 2:** a dotfiles PR.
- **Proposal 3:** waits for the simplification pass to land in both repos.

Four runs on 2.1.354 on 2026-12-21 checked proposal 2. With the four family names, `opus` ran on 5.6 and `--model claude-opus-5-5` still ran on 5.5. With `claude-opus-5-5` listed beside the family names, `opus` ran on 5.5, which confirms the trap. `ANTHROPIC_DEFAULT_OPUS_MODEL=claude-opus-5-5` held `opus` on 5.5.

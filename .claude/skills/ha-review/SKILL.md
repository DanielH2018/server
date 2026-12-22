---
name: ha-review
description: Run a read-only review of the Home Assistant setup — automations, scenes, scripts, template sensors, lighting/fan logic, and HA config. Read-only; does NOT implement, deploy, or commit. Use when the user asks to review or audit Home Assistant for gaps, improvements, or additions.
argument-hint: "[deep]"
allowed-tools: Read, Grep, Glob, Bash, Agent
context: fork
agent: general-purpose
background: false
---

Run a read-only review of the Home Assistant domain: dispatch the `home-assistant-engineer` agent
(`.claude/agents/home-assistant-engineer.md`) REVIEW-ONLY, adversarially verify its High/Medium findings, and present a prioritized report.
**READ-ONLY: this skill reviews and recommends — it does NOT implement, deploy, or commit.**
Stop after the report; let the operator drive any changes.

This skill runs as a forked subagent, so the reviewer and skeptic hand-backs stay out of the
invoking session. The fork sees no conversation: its only input from the operator is
`$ARGUMENTS`. It cannot ask the operator anything, so step 5 hands the open question back.

## 1. Prime from memory FIRST (the signal-booster — do this before dispatching)
This is a **mature** setup: a cold agent will re-flag dozens of settled decisions. Before dispatching,
read the most recent `review-*-state` ledgers the store holds (`ls -1
"$HOME"/.claude/projects/-*-server/memory/review-*-state.md`; zero is a valid state — the
homelab-review fold archives a ledger two runs back) and the HA-relevant accepted-decision
("don't re-flag") memories from the auto-memory index, `review-standing-decisions` above all. Extract the don't-re-flag items **plus** the discipline: *verify a
candidate finding against the home-assistant role's CLAUDE.md **and its `docs/` split**
(`k8s/roles/home-assistant/docs/`: platform, lighting-and-presence, alerts-and-notifications,
climate-and-air, testing-and-tooling — most settled decisions live there, not in CLAUDE.md),
`sanctioned_writers.yml` (`k8s/roles/home-assistant/state/sanctioned_writers.yml`), and existing
automations BEFORE reporting it.* Pull this at runtime — never rely on a hardcoded list (it goes stale,
the exact failure mode these reviews keep finding).

## 2. Dispatch the reviewer
Dispatch `home-assistant-engineer` with `model: opus`. Its frontmatter keeps `model: inherit` for its
real engineering work, so a review dispatch must pass `model: opus` explicitly — a routine review must
never silently ride the session model. Only when the arguments ask for a **deep audit** (`deep`)
should you override with a bigger `model` (e.g. the session model).

**The agent is read+write — explicitly instruct it to make NO changes, only review.** Its prompt must
include:
- its **scope**: the home-assistant role (`k8s/roles/home-assistant/`) — automations,
  scenes, scripts, template sensors/macros, configuration — plus live state via `scripts/diagnostics/probe.py ha …`;
- the **repo conventions** — the `/config` on the PVC is installed from the role's ConfigMap on
  every pod start, so cite the role source under `k8s/roles/home-assistant/`, never a
  live `/config` path;
- its **don't-re-flag list** (from step 1) + the verify-first discipline;
- the **output format** below.

## 3. Output format the agent must return
Findings grouped **High / Medium / Low**. Each: a 1-line title, the `file:line` (role source), what's
wrong, and a concrete fix — tagged **[GAP] / [IMPROVEMENT] / [FEATURE]**. Note verified-clean areas in
one line. End with a **3-bullet top-priorities** summary. Report every finding you can tie to a `file:line`, with its severity; the
skeptic pass filters them.

## 4. Adversarially verify High/Medium findings (before they reach the report)
Reviews here have a misfire history, and a missed finding costs the operator too, so reviewers report
everything and this step filters. For
each High/Medium finding dispatch one **`skeptic`** agent (`.claude/agents/skeptic.md`), all in one
parallel message. That agent carries the refutation contract — where to look, the rule that a comment or a reassuring name is not
evidence, and the three verdicts — so don't restate it; give it the finding, its `file:line`, and
the HA-specific evidence it would not otherwise know to consult: the home-assistant role's CLAUDE.md
(accepted trade-offs + verification traps), the role's `files/`, `builder.py` and `sanctioned_writers.yml`,
and live state via `scripts/diagnostics/probe.py ha …` (mind the recorder-stale and alias-slug traps — the
`ha-edit-automation` skill, step 5, encodes them).

`skeptic` pins no `model`, so set it per dispatch, at least the tier of the reviewer that raised the
finding — the HA reviewer runs opus, so its Highs get `model: opus`. Verdicts: **CONFIRMED**
(refutation failed), **REFUTED** (cite the disproving evidence), **UNCERTAIN**. Refuted findings drop
to the one-line "refuted or settled" appendix; UNCERTAIN ones stay but are marked unverified.
Lows skip verification.

**A finding that re-raises a settled decision goes in the same appendix**, one line each, naming
the ruling, the `# DECIDED:` marker or the check that settles it. It is not refuted, but the
appendix is still its only place in the report: never the findings, never a verification table,
and never left out, because the appendix is how the operator sees it was raised and cleared.

## 5. Report
Your final message is the whole report, written out in full: the invoking session receives only
that message, so a summary of the report loses it. Present the findings grouped by severity with a
top-priorities shortlist, citing each finding's role-source `file:line`. **STOP.** Recommend next
steps; do not implement, deploy, or commit.

End the report with a `## Proposed review-state memory` section: the run's verified-correct and
deferred (don't-re-flag) outcomes, as the text a `review-<date>-state` memory would hold. That
memory is the established pattern that keeps the next review high-signal. Do not write it
yourself. The invoking session offers it to the operator and writes it on a yes.

The invoking session holds none of this skill's text, so open the section with this line,
addressed to it: `For the invoking session: offer this memory to the operator, and write it on a yes.`

Done when the final message holds every finding, the "refuted or settled" appendix, the top-priorities
shortlist and the proposed memory section.

## Notes
- `home-assistant-engineer` is a read+write agent — it MUST be told to review only.
- This skill is the **review** half only. Implementation (`/ha-edit-automation`) stays an explicit, operator-gated sequence — keep it out of this skill.
- For a whole-homelab review across the other domains, use `/homelab-review` (HA was split out of it
  into this skill).
- **DECIDED: `ha-review` stays its own skill, not a `/homelab-review` domain** (#2428,
  2026-09-24), despite low invocation counts.
  `evals/cases/homelab-review/007-ha-out-of-scope.json` asserts that `/homelab-review` treats Home
  Assistant as OUT of scope, so folding this skill in contradicts a live eval case. Re-open the
  question by changing that case first.

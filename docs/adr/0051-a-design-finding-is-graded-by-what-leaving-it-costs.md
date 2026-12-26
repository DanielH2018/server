---
id: "0051"
title: How Design Findings Are Graded
status: Accepted
date: 2026-12-18
governs:
  - "scripts/dev/fanout_lib/review/review_record.py#DECIDED: a design finding keeps the medium floor"
---

# How Design Findings Are Graded

## Status

Accepted on 2026-12-18. The operator chose option (b) of
[#12649](https://github.com/DanielH2018/server/issues/12649): "Let's go with B for the design
category." This record is the revisit that
[Design Checks While Writing Code](0038-design-is-checked-where-code-is-written.md) asks for, and it refines that
record's reviewer category. The [Design Checks While Writing Code](0038-design-is-checked-where-code-is-written.md) record's decision otherwise stands.

## Context

[Design Checks While Writing Code](0038-design-is-checked-where-code-is-written.md) gave the fan-out reviewer a `design` category, and set a revisit trigger: fewer than
one `design` finding in five reaching the fix round over 50 reviewed batches.

The review records on both hosts met that trigger. They were read on 2026-12-18 for #12649:

- The records since 2026-11-19 cover about 993 batches. The reviewer raised 313 `design`
  findings in 266 of them.
- 10 of the 313 reached the fix round, about 3%.
- 303 of the 313 were graded `low`. `review_record.py:actionable` takes a finding only at
  medium severity or worse, so a `low` design finding is never acted on. 69 of them had a
  confidence of 0.5 or more.
- The prompt's `design` paragraph said nothing about severity. The reviewer graded a design
  finding `low` by default, because the code works.

The static secret-use check shows what that default missed. It grew to 6,852 lines over about
ten fan-out batches from 2026-12-10, and was deleted on 2026-12-17. The reviewer raised only
local `design` findings on it, each graded `low`.

#12649 offered three options:

- (a) Let `actionable` take a `design` finding at any severity above the confidence floor, as
  it takes a vacuous `test` finding.
- (b) Tell the reviewer how to grade a `design` finding's severity.
- (c) Drop the category, and keep `repo_guards.py`'s `branch adds:` advice as the only design
  check.

## Decision

The reviewer grades a `design` finding by what leaving the code costs, not by whether it is a
defect. The `design` paragraph of `scripts/dev/fanout_lib/review/review_system_prompt.md`
holds the rubric:

- `medium` when later code is likely to build on what the finding would remove: a second
  implementation, a new module, class or check, an option on an interface other code calls,
  or a mechanism the change grows one case at a time.
- `low` only when the cost stays inside the change: a few lines in one function, or a
  parameter or helper nothing outside the change calls or copies.

The actionable threshold does not change. `ACTIONABLE_SEVERITIES` in
`scripts/dev/fanout_lib/review/review_record.py` carries the marker.

`fanout.py stats` prints a `design findings:` line: the number raised, and the number and
share that reached the fix round. The share is read from each record's `actionable` list.

## Consequences

Severity stays the one lever, so a design finding still has to clear the confidence floor.
A reviewer that grades a local finding `medium` sends the fix round code it would not have
touched. The [Design Checks While Writing Code](0038-design-is-checked-where-code-is-written.md) record's rule that a `design` finding only takes code out bounds what that costs.

The rubric is prose in the reviewer's prompt, as the [Design Checks While Writing Code](0038-design-is-checked-where-code-is-written.md) record's restriction is. Nothing checks
how the reviewer applies it. The `design findings:` line is the measure.

The rubric judges what the diff adds. A change whose approach is the wrong shape, as the
secret-use check's was, still reaches the reviewer one batch at a time. The rubric's "a
mechanism the change grows one case at a time" names that shape inside one diff, and no more.

To measure the change, run `fanout.py stats` with a `--dir` for each host's record directory
and `--since` the landing date. Revisit again if, over the next 50 reviewed batches, the
share acted on stays under one in five. Option (a) and option (c) are the next candidates.

## Governs

`scripts/dev/fanout_lib/review/review_record.py:ACTIONABLE_SEVERITIES` carries the
`# DECIDED:` marker. The rubric itself is the `design` paragraph of
`scripts/dev/fanout_lib/review/review_system_prompt.md`, which the reviewer reads verbatim and
so carries no marker.

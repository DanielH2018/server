---
id: "0040"
title: Checks for Dead and Copied Code
status: Accepted
date: 2026-11-19
governs:
  - "pyproject.toml#BLE001 and ARG005 stay off"
---

# Checks for Dead and Copied Code

Three kinds of dead or copied Python fail a commit: a name nothing uses, a test that copies another
test, and a parameter nothing reads. A cleanup also has to add a check that stops the next case.
This is in force today.

## Status

Accepted on 2026-11-19. It follows [Design Checks While Writing
Code](0038-design-is-checked-where-code-is-written.md), which set every such check aside.

## Context

That record found that each design standard reached the tree as a sweep, and that no sweep left a
check behind. The same day the operator asked for the gates it had set aside. Each candidate was
measured on `master` before it was built, and the measurement decided which became a gate.

**Dead names.** Five days after the 2026-11-14 vulture sweep, vulture reported nine names, eight of
them added since. Two were dead and were deleted. Six had a caller vulture cannot see: a fixture a
test requests for its effect, a keyword in a fake's signature, a function that a script with no
`.py` suffix calls. One was dead in a file whose changes need the operator's approval to land. A
tenth appeared while the change waited to land: a dataclass field that the fan-out run manifest
records and no code reads back.

**Copied tests.** `scripts/dev/duplicate_tests.py` reported 20 groups of tests with identical
bodies, 62 tests in 42 files. The signal is exact: two tests are a copy when their arguments,
decorators and parsed bodies match.

**Tests named for a removal.** The `prune-tests` name patterns matched 160 tests in 101 files, and
most are sound tests of code that handles a removal. The skill puts the true hits for the
neighbouring pattern at about one in twenty.

**Unused parameters and blind excepts.** At the time, ruff's rules flagged:

| Rule | Whole tree | Outside tests |
|---|---|---|
| `ARG001` unused function argument | 646 | 41 |
| `ARG002` unused method argument | 113 | 3 |
| `ARG005` unused lambda argument | 608 | 21 |
| `BLE001` blind except | 90 | 84 |

A read of 8 of the 44 `ARG001` and `ARG002` hits outside tests found 3 dead parameters and 5 slots a
fixed signature must accept. The hits inside tests are fakes that mirror the signature of what they
replace. The 84 blind excepts outside tests cluster where a broad catch is the design: hooks that
must not crash a session, monitor-bridge checks that must not take the exporter down, and the
byte-pinned karakeep script. No commit in the earlier record's rework sample was about a broad
except.

## Decision

Three classes fail a commit, and one rule is prose with a reviewer behind it.

- **A Python name nothing uses** fails the `vulture` prek hook. `[tool.vulture] ignore_names` in
  `pyproject.toml` is its allowlist, and each entry sits under a comment naming its caller.
- **A test whose body is a copy of another test's** fails the third ratchet,
  `tests/_ratchet_census.py:COPIES`, against `tests/repo/copied_tests_allowlist.txt`. Entries only
  fall.
- **A parameter a function never reads** fails ruff's `ARG001` and `ARG002` outside tests. A slot a
  fixed signature must accept takes a leading underscore. The files that held a hit when the rules
  were selected started as per-file ignores.
- **A cleanup ends with a check.** A change that removes instances of a pattern adds the check that
  fails on the next instance, or its commit message says why no check can. `CLAUDE.md` states it,
  the fan-out reviewer reports its absence as a `convention` finding, and the PR template carries a
  checkbox.

Four candidates stay off. `BLE001` and `ARG005` are not selected. Tests named for a removal are not
gated: the fan-out reviewer's `design` category covers them. Complexity limits are not selected,
because the rework sample held no commit that one would have caught.

## Consequences

The vulture hook took 6.5 seconds when it was added, on every commit that touches a `.py` file,
`pyproject.toml` or `uv.lock`. `scripts/dev/prek_durations.py` reports what it costs.

vulture cannot tell three sound shapes from dead code: a fixture requested for its effect, a keyword
in a fake's signature, and a dataclass field kept as a record. Each new one costs a session one line
in `ignore_names`. The estimate when the hook landed was one such edit a day across all sessions,
and the fourth class appeared within the hour.

A gate over the whole tree lands against a moving `master`. The vulture change went red once on a
name that landed while it stood in the landing line. A change that adds such a gate refreshes its
allowlist up to the merge.

Nothing stops a session listing a dead name in `ignore_names`, or adding its file to the per-file
ignores. The entry is visible in the diff, and for the ratchets the merge-base check refuses a
raised entry.

Two other options from the earlier record were settled later:

- A count of raw-dict signatures outside parse modules became `branch adds:` advice
  (`scripts/lib/branch_adds.py:added_advice`), not a ratchet. Of a 24-signature sample, fewer than
  half were a parsed value travelling past its parse.
- A migration lists the names it retires in a `<migration>.retirements.yml` file
  (`scripts/lib/facts/retirements.py`). It is the only option that reaches the larger half of the
  rework, the code a migration made obsolete. A list is deleted when its migration's work closes.

The decision was to be revisited if the share of rework that removes wrong-shape code did not fall,
or if `ignore_names` grew mostly by dead code that sessions chose to list.

**The result, measured 2026-12-18 over the 30 days before it.** Neither condition holds, so the
decision stands.

| Measure | 2026-11-19 | 2026-12-18 |
|---|---|---|
| Commits on `master`, and those with a cleanup verb | 1,944 and 485 | 1,785 and 372 |
| Every eighth candidate, and the rework among them | 59 and 34 | 46 and 22 |
| Rework made obsolete, wrong shape when written, mixed | 18, 12, 4 | 12, 6, 4 |
| Median age of datable wrong-shape code at removal | 41 days (11) | 45.5 days (6) |
| `ignore_names` entries | 84 | 101 |
| Tests in `copied_tests_allowlist.txt` | 62 in 42 files | 24 in 22 files |
| `ARG001` and `ARG002` per-file ignores | 26 | 0 |
| `vulture` hook per commit | 6.5 s | 7.8 s |

- Wrong-shape code fell from 12 of 34 rework commits to 6 of 22. Six cases are within the noise of a
  sample this size.
- Five of the six wrong-shape removals were code written before 2026-11-19, so they do not test the
  gates.
- The sixth was written after the gates: the static secret-use check, 6,852 lines with its tests,
  written on 2026-12-10 and deleted on 2026-12-17. Fan-out batches under the `design` reviewer built
  and grew it. Its mistake was the approach, not a name or a parameter, and none of these gates or
  of the earlier record's set-aside options reaches that class.
- `ignore_names` gained 21 names in 12 commits and lost 4. Each gained name has a caller vulture
  cannot read, so none is dead code a session chose to list.
- The share made obsolete did not move (18 of 34, then 12 of 22). The retirement manifest is the
  option that reaches it.

The earlier record's `design` category met its own revisit trigger: 10 of 313 `design` findings
reached the fix round over about 993 batches. [How Design Findings Are
Graded](0051-a-design-finding-is-graded-by-what-leaving-it-costs.md) records the ruling.

## Governs

`pyproject.toml` carries the one marker, where `BLE001` and `ARG005` would be selected. The
gates themselves are the `vulture` hook in `prek.toml`, `tests/_ratchet_census.py:COPIES` and
the `ARG001` and `ARG002` entries of `[tool.ruff.lint] select`.

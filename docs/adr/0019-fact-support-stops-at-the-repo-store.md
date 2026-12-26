---
id: "0019"
title: Fact Checks Cover Only the Repo
status: Accepted
date: 2026-10-10
governs: []
---

# Fact Checks Cover Only the Repo

The automated checks on documentation facts cover the repo only, not Claude's memory files. That
ruling on memory holds. The lock file this record kept is retired.

## Status

Accepted on 2026-10-10.
[Fact Checks Are a Notice on Each Change](0023-fact-support-is-a-diff-notice.md) retired the lock,
and [One Check per Kind of Fact](0031-each-kind-of-fact-has-one-stateless-detector.md) widened the
checks to rules, skills and agents.

## Context

The checks gave every `CLAUDE.md` section a status from the files and symbols it cites, recorded
their hashes in `docs/facts.lock`, and failed CI when one moved. The rest of the plan would have
done the same for Claude's memory store, with a timer, a status file, a session banner and an agent
that re-verified stale entries.

A survey on 2026-10-10 measured both halves:

- 153 of the 192 lock rows cited paths only, so passing meant that the files still existed.
- Citations of content (symbol, YAML, test and marker) moved 10 times in 30 days, and 3 of those
  moves came with a prose fix. That was the lock's real yield.
- The memory store was shrinking as durable claims moved into tracked docs and checks.

The half that was not built would have cost more than the shrinking store it protected.

## Decision

Fact support covers `CLAUDE.md` sections only. The memory half is not built, and the code that
served only it is removed.

The lock stays while its content citations find prose fixes. When `fact_status.py report --days 60`
shows fewer than two actual moves, the lock is retired and `lint` stays with its prose rules.

The lint rule that flagged counts in prose is removed too. About 80% of its warnings were stable
descriptions, and none had been acted on.

## Consequences

**A memory entry gets no status and no re-verification.** `memory-upkeep.py` reports a memory that
names a deleted path, and durable claims move into docs and checks.

**The lock had a measured exit**, so retiring it would not need a debate.

**Building the memory half means starting from this record.** The design of 2026-09-19 was a local
plan file and was never committed.

## What changed since

- [Fact Checks Are a Notice on Each Change](0023-fact-support-is-a-diff-notice.md) replaced the lock
  with a notice on each diff, by its own measurement rather than the criterion above.
- [One Check per Kind of Fact](0031-each-kind-of-fact-has-one-stateless-detector.md) extends fact
  support to `.claude/rules`, skills and agents. The ruling on memory stands.

## Governs

None. The decision is a scope, and no single line enforces it.
`relations.py` held the four remaining statuses until
[Fact Checks Are a Notice on Each Change](0023-fact-support-is-a-diff-notice.md) retired them with the lock.

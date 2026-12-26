---
id: "0023"
title: Fact Checks Are a Notice on Each Change
status: Accepted
date: 2026-10-17
governs:
  - ".github/workflows/ci.yml#the notice never blocks a merge"
---

# Fact Checks Are a Notice on Each Change

A diff that moves something a `CLAUDE.md` section cites gets a notice on the pull request. The
notice never blocks a merge. The lock file that used to block it, `docs/facts.lock`, is deleted.
This is in force today.

This record amends [Fact Checks Cover Only the Repo](0019-fact-support-stops-at-the-repo-store.md).
That record's scope still stands: fact support covers instruction files in the repo, and nothing
outside it.

## Status

Accepted on 2026-10-17. [One Check per Kind of
Fact](0031-each-kind-of-fact-has-one-stateless-detector.md) changed part of it.

## What changed since

- **The notice stays advisory.** The operator ruled on 2026-11-13 that it may block again if a
  measurement showed enough yield. The measurement the same day failed: 3 of the 48 moved rows that
  nobody edited left a false sentence, against the 20% needed.
- **What reopens that question.** A later replay must show both: at least 20% of the graded unedited
  rows left a false sentence, and the projected acknowledgements stay below 116 in 30 days. The
  replay code is deleted. To measure again, restore `scripts/lib/facts/replay.py` from `d494d4084`
  and grade its unedited rows.
- **A changed test gives no row.** The operator narrowed this on 2026-12-16, because the test's own
  run checks the claim. A deleted cited test still gives a `gone` row. Over 30 days to 2026-12-14,
  none of 50 graded rows had left a false sentence.

## Context

**The criterion for retiring the lock was not met.** The earlier record retires the lock when
`fact_status.py report --days 60` shows fewer than two actual moves across the symbol, YAML, test
and marker forms. On 2026-10-17 the report ran on `origin/master` at `b645456b8`. The lock was
younger than the 60-day window. The precision table and the replay summary read:

```text
Lock precision since 2026-08-18T21:55:54Z (60 days, 187 lock commits)
  form     potential  actual  ratio
  path            27       3  0.11
  symbol           4       2  0.50
  yaml             4       3  0.75
  test             7       2  0.29
  marker           0       0  -

Notice replay over the window, which the lock is younger than
  commits in the window       3013
  commits carrying a notice   36
  notices, by kind            gone 4, moved 40
  prose-edited, by kind       gone 2, moved 27
  moved rows                  40 (27 with the section's prose edited)
  crashes                     0
  content-form lock moves     15: listed 15, hashing 0, split 0, miss 0
  path-form lock moves        27 (context: a path atom hashes its path, so no diff moves it)
  lock commits where a row's python changed  0 (context: precision skips their rows)
```

The content forms show 15 potential moves and 7 actual, so the criterion does not fire. The lock
still finds prose fixes.

**The lock's cost.** At `70591c307`, 116 of the 1,282 commits in 30 days were lock commits. A
Renovate PR that bumps a cited YAML key stayed red until a person committed a `verify` to it. On
2026-09-22 a master push run failed on the lock test.

**The notice ran beside the lock for five days.** The plan asked for 30 days, and the operator
shortened it on 2026-10-17. The window ran from 2026-10-12T21:14:44Z to 2026-10-17T21:14:44Z and
held 4 graded content moves. The plan expected about 5 a month, so a parity miss that happens about
once a month could go unseen. All three checks passed:

- **The replay:** `report --days 5 --json` covered 351 commits. 8 carried a notice, all `moved`, and
  7 of those had the section's prose edited. 0 crashed. All 4 content-form lock moves were `listed`,
  with 0 `miss`, 0 `hashing` and 0 `split`.
- **No CI crash:** no `notice-step-failed` artifact was created in the window, across 1002 PR runs.
- **Delivery:** 4 of 4 moves had a PR run that carried a notice titled with the moved unit.

**The `notice_replay` record.** The JSON below is a reconstruction, because `report` cannot re-run
an earlier window. It was built on 2026-10-17 with `now` pinned to the window's end. It starts at
the last lock commit before the window, so it counts 358 commits and 9 notices rather than 351 and
8. The four content-form moves match the graded run exactly.

```json
{
  "start": "cfe3bfa43869db76afd5613d897847ca2fcfddc0",
  "commits": 358,
  "commits_with_notice": 9,
  "notices": {"moved": 9},
  "prose_edited": {"moved": 8},
  "moved": 9,
  "moved_prose_edited": 8,
  "crashed": [],
  "content_lock_moves": [
    {"commit": "fa09d3a089e0792f3430ec9c3c5a0d507c7d6b0f", "committed_at": "2026-10-12T22:53:42Z", "unit": "k8s/roles/observability/CLAUDE.md#One config change, one restart", "atom": "k8s/roles/observability/defaults/main.yml:observability_stabilise_workloads", "class": "listed"},
    {"commit": "2226b7b6169ff010ad3dd5b29efa65344acbebf8", "committed_at": "2026-10-17T13:52:50Z", "unit": "k8s/roles/observability/CLAUDE.md#Flux in the metrics plane", "atom": "k8s/roles/observability/defaults/main.yml:observability_ksm_flux_resource_state", "class": "listed"},
    {"commit": "529b695c10ad9717b29babc77898b64adf35f33e", "committed_at": "2026-10-17T14:32:35Z", "unit": "k8s/roles/node-exporter/CLAUDE.md#The textfile collector directory", "atom": "k8s/roles/monitor-bridge/files/verdicts/host_cgroups.py:claude_cgroup_verdict", "class": "listed"},
    {"commit": "63c40007c8f9e46a3f7aa3b2d6f7ee0279cc4fab", "committed_at": "2026-10-17T20:23:49Z", "unit": "k8s/roles/registry/CLAUDE.md#Notable", "atom": "scripts/renderer/renderer_lib/images.py:ghcr_refs", "class": "listed"}
  ],
  "content_notices": [
    {"commit": "cfe3bfa43869db76afd5613d897847ca2fcfddc0", "unit": "k8s/roles/flux/CLAUDE.md#How the render meets the fleet guards"},
    {"commit": "fa09d3a089e0792f3430ec9c3c5a0d507c7d6b0f", "unit": "k8s/roles/observability/CLAUDE.md#One config change, one restart"},
    {"commit": "aba4c2e7bc6f7ca6ebe8c7d5d8f65965f8446ab1", "unit": "ansible/roles/setup/homelab_builder/CLAUDE.md#The dispatcher and the arm"},
    {"commit": "b7d8f0ef5bc4f2e415e948eec158d141b7c37f7b", "unit": "ansible/roles/setup/homelab_builder/CLAUDE.md#What the builder half writes (H3.5a)"},
    {"commit": "e9cb97abb4ac93b55c48412d2c8587677c4bb5f1", "unit": "k8s/roles/manifests/CLAUDE.md#Rules a caller can break"},
    {"commit": "e59b5dde918eba2b432604a43c093a0cd16ed50e", "unit": "k8s/roles/flux/CLAUDE.md#How the render meets the fleet guards"},
    {"commit": "2226b7b6169ff010ad3dd5b29efa65344acbebf8", "unit": "k8s/roles/observability/CLAUDE.md#Flux in the metrics plane"},
    {"commit": "529b695c10ad9717b29babc77898b64adf35f33e", "unit": "k8s/roles/node-exporter/CLAUDE.md#The textfile collector directory"},
    {"commit": "63c40007c8f9e46a3f7aa3b2d6f7ee0279cc4fab", "unit": "k8s/roles/registry/CLAUDE.md#Notable"}
  ],
  "path_lock_moves": [],
  "python_changed": []
}
```

**`gone` rows.** The five-day window held no `gone` row. The 60-day replay above holds 4, and 2 of
those came with a prose edit to the citing section.

**Agent sessions do not read the notice.** `gh pr checks` and `gh run view` show neither the job
summary nor the annotations. While the lock still blocked, that cost nothing.

## Decision

The lock is retired. `docs/facts.lock`, the `verify`, `reverify`, `forget` and `status` subcommands,
the `facts-reverify-changed` hook and the hash test are deleted. `fact_status.py lint` stays, and a
suite test runs it over every section, blocking on every error rule. The diff notice is the only
signal that a diff moved a cited atom, and it never blocks a merge.

The earlier record's criterion did not decide this. The report shows 7 actual content moves in 60
days, and the criterion fires below two. The lock is retired because the notice measured the same
moves without it: all 15 content-form lock moves in 60 days were `listed`, with no `miss`.

The notice keeps `gone` rows. They cost no annotation slot, because path rows sort after content
rows. This rests on the 60-day replay alone, where 2 of 4 led to a prose edit.

## Consequences

**A moved atom no longer blocks a merge.** A PR that moves a cited symbol, YAML key, test or marker
gets a green check and a notice. Prose that nothing re-derives loses its blocking coverage for
content atoms. The whole-tree lint test keeps blocking on what it can derive from one commit: a
citation that no longer resolves, an ambiguous marker prefix, a retired host and a Renovate-managed
citation.

**The notice does not depend on GitHub.** Its source is `fact_status.py notice --since
origin/master`. The CI step runs that command against the base it computes, once per output format.
The job summary and the check-run annotations are two views of one output.

**An agent session must fetch the notice.** It runs the command locally, or reads the annotations
through the check-runs API.

**The five-day sample is small.** Four graded moves in five days is the only evidence for parity. A
rare class of miss could appear only after the lock is gone, and nothing would then turn it red.

**Reversing this record costs more the longer it stands.** It means restoring the lock from git
history and re-verifying every section whose atoms moved since.

## Governs

The `DECIDED:` marker on the notice step's comment in `.github/workflows/ci.yml`, which says
that the notice never blocks a merge.

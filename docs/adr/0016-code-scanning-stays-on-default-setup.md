---
id: "0016"
title: Code Scanning on Default Setup
status: Superseded by ADR-0024
date: 2026-09-02
governs:
  - "scripts/diagnostics/probe_lib/ha.py#state the floor instead of leaving it to the platform default"
  - "k8s/roles/homelab-mcp/files/safe_reads.py#state the floor instead of leaving it to the platform default"
---

# Code Scanning on Default Setup

This record is superseded by [Code Scanning Is Off](0024-code-scanning-is-off.md). It kept CodeQL
on GitHub's default setup. The code changes it made to satisfy CodeQL remain.

## Status

Superseded by that record on 2026-10-18. Accepted on 2026-09-02.

## Context

Default setup reads no CodeQL configuration, so no query or path could be excluded and each false
positive was dismissed by hand. A dismissal did not survive a refactor, because an alert is
identified by its location. To 2026-09-02 there were 44 alerts, 31 dismissed by hand and 12 fixed in
code, and five dismissed ones had come back.

The options were:

- **Advanced setup**, a hand-owned workflow with filters. It has to reproduce what default setup
  does for free, and its filters cannot limit one query on one path. Excluding test paths would
  also drop the query that guards secret logging there.
- **A config file on default setup**, which only an organization repository can use.
- **Inline suppression comments**, which need advanced setup and another action to act on them.
- **Removing the flagged shape in code**, the only fix that survives a move.

## Decision

Code scanning stays on default setup. A false positive is removed at its source where possible, and
dismissed by hand where not.

The TLS calls therefore state their protocol floor in a `tls_context()` helper. The test membership
assertions were to stay dismissed.

## Consequences

**Coverage stayed whole**, with no query or path excluded, at the price of a hand dismissal for each
recurrence.

**The remaining dismissals were later removed in code too** (2026-09-04): exact comparisons in the
tests, a path check the query recognizes in the artifacts server (whose code has since left this repo),
and the rotation registry's key renamed to `entries:`.

## Governs

- `scripts/diagnostics/probe_lib/ha.py` — the `tls_context()` marker in the probe library.
- `k8s/roles/homelab-mcp/files/safe_reads.py` — the same marker in the MCP
  server's ship list.

Both markers explain why the TLS floor is stated rather than inherited. Neither enforces the
setup choice itself; nothing does, because a setup choice lives in repository settings rather
than in the tree.

---
id: "0015"
title: Diagrams Drawn in D2
status: Accepted
date: 2026-08-24
governs: []
---

# Diagrams Drawn in D2

A diagram that someone draws by hand is to be written in D2, not Mermaid. The choice stands, but no
render pipeline exists and the site has no D2 source.

## Status

Accepted on 2026-08-24, as the choice of tool only.

## Context

The site has three kinds of diagram:

| Kind | Source | Rendered by |
|---|---|---|
| Content comes from the tree | the tree itself | a generator |
| Someone draws it | a checked-in source file | the subject of this record |
| Neither | a committed SVG | an escape hatch |

Only the middle kind needed a decision. Mermaid was the obvious candidate, because the site's theme
renders it from a fenced block with no extra binary or CI step.

Mermaid was tried on the backup chain, which has nested containers, two storage tiers and edges that
cross between them. It routed those edges so badly that the picture asserted relationships the
system does not have. A diagram that misleads is worse than none, because a reader believes it.

## Decision

A diagram somebody draws is D2 source at `docs/diagrams/*.d2`, rendered to a committed SVG under
`docs/assets/generated/`. Mermaid is not used on this site.

The SVG is committed beside its source, so the site stays a static tree that any host can serve.

## Consequences

**D2 is a second binary** that needs a pinned version on the build host and in CI. Because of that
cost, the pipeline was never built.

**A committed SVG can go stale.** A changed `.d2` with an old `.svg` shows the old picture while the
diff shows the new one. A `--check` hook that renders to a temporary directory and compares would
catch it. The hook must not render in place.

**Nothing but this record says no to Mermaid**, until the pipeline exists.

[The unexecuted steps](../archive/docs-ui-and-adrs/diagrams-plan.md) are archived.

## Governs

No single line. `governs:` is empty: no code enforces this yet, which is itself recorded
above.

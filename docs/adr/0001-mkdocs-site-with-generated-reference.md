---
id: "0001"
title: This Docs Site
status: Accepted
date: 2026-08-24
governs: []
---

# This Docs Site

Some pages of this site are generated from the repo and the rest are written by hand. The decision
holds, except that Zensical builds the site in place of MkDocs Material. Its hand-written pages sit in folders that match the sidebar.

## Status

Accepted on 2026-08-24.
[Docs Folders Match the Sidebar](0044-docs-pages-live-in-directories-that-mirror-the-nav.md) changed
where the hand-written pages live on 2026-12-02.
[Zensical Builds the Docs Site](0055-zensical-builds-the-docs-site.md) changed the builder on
2026-12-29. The rest stands.

## Context

Three facts about the repo set the scope.

**Nothing assembled the repo's facts into one readable place.** Answering "what runs here, on which
host, behind which auth, backed up how" meant reading the tree.
[All Services](../reference/services.md) and [All Hosts](../reference/hosts.md) are what this
decision produced. Two generators already solved parts of the problem, but each wrote a standalone
HTML file with no navigation between them.

**Hand-maintained facts drift.** Counts in instruction files had gone stale often enough that the
files warned against keeping them by hand.

**Decisions were recorded in four places that did not reference each other:** `# DECIDED:` markers
at the lines they govern, archived planning documents, design documents and review ledgers. A new
record set that ignored these would have been a fifth registry.

A flat generated index was the alternative: one HTML page with no navigation and no search. It is
cheaper, and it fails the same way the two generators did. A page nobody can navigate from is a page
nobody opens twice.

## Decision

An MkDocs Material site, served by nginx from a hostPath on `daniel-box` behind Traefik and
Authelia. Its content divides into three layers:

- `docs/reference/` is generated from the repo by a cron and never hand-edited.
- `docs/adr/` is written once and amended only by supersession.
- The hand-written documents stay hand-written.

The generators read the host packages (`hosts/*/package.yml`), the component units and timers, and
the service inventory.

## Consequences

**The site is pinned to `daniel-box`.** A hostPath is node-local, so that node going down takes the
docs with it. The alternative was to put a repo checkout and a git credential into a pod.

**Freshness needs two signals, not one.** A page's `generated_at` frontmatter records when its
content last changed. The served `build-info.json` records when the cron last ran, and is never
committed. One field for both would rewrite every page on every run, about 730 commits a year for no
content change.

**Generated pages are hostile to any hook that rewrites files.** A generator that emits
non-canonical output makes the cron's commit fail on every run. Every generator emits canonical
output, and Vale excludes `docs/reference/` for the same reason.

**A hostPath bind mount follows the inode, not the path.** Swapping a freshly built directory over
the served one leaves the pod on the old inode, and nginx answers 403 until a restart. The build
syncs the site in place.

**The backfill is a real cost.** Recording earlier decisions meant reading the archive, the design
documents and the markers, and writing each record by hand.

## Governs

Nothing by a single line. This decision is enforced by the existence of the site and its
generators rather than by a trade-off at one place in the code, so `governs:` is empty.

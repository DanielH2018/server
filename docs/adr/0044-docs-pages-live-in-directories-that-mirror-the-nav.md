---
id: "0044"
title: Docs Folders Match the Sidebar
status: Accepted
date: 2026-12-02
governs:
  - "mkdocs.yml#a hand-written page lives in the directory of its nav section"
---

# Docs Folders Match the Sidebar

A hand-written docs page lives in the folder of the sidebar section that lists it, and a moved
page's old address redirects to the new one. This is in force today.

## Status

Accepted on 2026-12-02. It supersedes in part [This Docs
Site](0001-mkdocs-site-with-generated-reference.md), which kept every hand-written page where it
was.

## What changed since

- **Zensical writes the redirects** (2026-12-29). It reads the same `redirect_maps`, and the
  `mkdocs-redirects` package is gone. [Zensical Builds the Docs Site](0055-zensical-builds-the-docs-site.md)
  has the reason.
- **Generated pages can be listed under any section** (2026-12-16). *All hosts* opens Hosts, *All
  services* opens Services, *Decision markers* sits under Decisions, and *Scripts*, *Repo size* and
  *Doc freshness* sit under The Repo. Their files stay in `docs/reference/`, because the
  docs-refresh cron stages only that folder and a hook protects it from hand edits.
- **A page about one service's internals is not on the site** (2026-12-27). The operator wants the
  sidebar and the search to hold only pages they use. A page that only explains how one service is
  built, or records one investigation, lives in `k8s/roles/<role>/docs/` or
  `hosts/components/<component>/docs/`, and the `CLAUDE.md` beside it names it. A page with steps the
  operator takes stays. A removed page's old address redirects to a page that is still on the site.
- **An internal page with no role or component lives in `docs/internal/`** (2026-12-27).
  `exclude_docs` keeps that folder out of the build, so a page on the site names one of its pages by
  path and does not link it.
- **The archive is out of the search** (2026-12-27). It held 37% of the search entries. Its pages are
  still served, and links to them work.
- **The sidebar lists only the pages the operator uses, and the search reads only those**
  (2026-12-31). The other pages are still built, and links to them work. `not_in_nav` in
  `mkdocs.yml` names their folders, and `scripts/docs/build_docs.py:search_the_sidebar` cuts the
  search index. An ADR is reached through [All
  Decisions](index.md).

## Context

[This Docs Site](0001-mkdocs-site-with-generated-reference.md) left the hand-written pages flat
under `docs/`. The nav named each page in place, because moving one would break every reference to
it in `CLAUDE.md`, the role docs and the skills. Nothing could find those references: the guards
covered relative Markdown links, nav entries and line-numbered citations, and not a bare
`docs/<page>.md` in prose, a comment or a script.

The flat directory grew to 67 pages. A page's section was visible only in `mkdocs.yml`, and a nav
group was a heading with no counterpart on disk. The operator asked for the directories to match the
site's sections.

Three things had to exist before a move was safe:

- A check that every bare `docs/<page>.md` mention resolves. The `docs-path-mentions-resolve` row of
  `tests/repo/census_rows/test_census_rows_text.py` holds it, using
  `scripts/lib/facts/citations.py:docs_path_mentions`.
- A way to rewrite the references a move leaves behind. `fact_status.py mv` already rewrites
  instruction files, live docs and full-line comments.
- A way to keep a moved page's old URL working. Alert `runbook_url` annotations, notifications
  already sent and bookmarks all name the path a page had when they were written.

## Decision

Each top-level nav section has a directory under `docs/`, and each subgroup has a subdirectory under
its section's directory. A hand-written page lives in the directory of the section that lists it.
`docs/reference/` and `docs/adr/` were already their sections' directories, so they do not move.

A moved page's old URL redirects to its new one through the `redirects` plugin's
`redirect_maps` in `mkdocs.yml`.

## Consequences

- Moving a page between sections means moving its file, rewriting its citations, and adding a
  redirect. Regrouping the nav alone is no longer enough.
- `redirect_maps` only grows. A stale entry costs one generated stub page. Removing an entry breaks
  any link still pointing at the old path, and nothing tracks those links.
- ADRs and archived pages keep their relative links working, but their prose may still name a page's
  path from before the move. The dead-mention row checks ADRs and skips `docs/archive/`.
- To reverse this decision, move the pages back to `docs/` and keep the redirects. The old URLs then
  point at the new flat paths.

## Governs

- `mkdocs.yml#a hand-written page lives in the directory of its nav section`

---
id: "0044"
title: Docs pages live in directories that mirror the site navigation
status: Accepted
date: 2026-12-02
governs:
  - "mkdocs.yml#a hand-written page lives in the directory of its nav section"
---

# ADR-0044: Docs pages live in directories that mirror the site navigation

## Status

Accepted on 2026-12-02. The operator approved the reorganisation that this record governs.
It supersedes in part [ADR-0001](0001-mkdocs-site-with-generated-reference.md), whose
*Decision* kept every hand-written page where it was.

Amended on 2026-12-16. The operator approved listing generated pages outside the Reference
section: *All hosts* opens Hosts, *All services* opens Services, *Decision markers* sits under
Decisions, and *Scripts*, *Repo size* and *Doc freshness* sit under The Repo. Their files stay in
`docs/reference/`, because the docs-refresh cron stages only that directory and the hook that
rejects a hand edit protects it. The *Decision* below still binds every hand-written page.

## Context

ADR-0001 left the hand-written pages flat under `docs/`. The nav named each page in place,
because moving one would break every reference to it in `CLAUDE.md`, the role docs and the
skills. Nothing could find those references: the guards covered relative Markdown links,
nav entries and line-numbered citations, and not a bare `docs/<page>.md` in prose, a
comment or a script.

The flat directory grew to 67 pages. A page's section was visible only in `mkdocs.yml`,
and a nav group was a heading with no counterpart on disk. The operator asked for the
directories to match the site's sections.

Three things had to exist before a move could be safe:

- A check that every bare `docs/<page>.md` mention resolves. The
  `docs-path-mentions-resolve` row of `tests/repo/census_rows/test_census_rows_text.py`
  holds it, using `scripts/lib/facts/citations.py:docs_path_mentions`.
- A way to rewrite the references a move leaves behind. `fact_status.py mv` already
  rewrites instruction files, live docs and full-line comments.
- A way to keep a moved page's old URL working. Alert `runbook_url` annotations,
  notifications already sent and bookmarks all name the path a page had when they were
  written.

## Decision

Each top-level nav section has a directory under `docs/`, and each subgroup has a
subdirectory under its section's directory. A hand-written page lives in the directory of
the section that lists it. `docs/reference/` and `docs/adr/` were already their sections'
directories, so they do not move.

A moved page's old URL redirects to its new one through the `mkdocs-redirects` plugin's
`redirect_maps` in `mkdocs.yml`.

## Consequences

- Moving a page between sections means moving its file, rewriting its citations, and
  adding a redirect. Regrouping the nav alone is no longer enough.
- `redirect_maps` only grows. A stale entry costs one generated stub page. Removing an
  entry breaks any link still pointing at the old path, and nothing tracks those links.
- `mkdocs-redirects` is pinned exactly in `pyproject.toml`. Release 1.2.3 depends on
  `properdocs`, a second MkDocs fork, which the site does not use.
- ADRs and archived pages keep their relative links working, but their prose may still
  name a page's path from before the move. The dead-mention row checks ADRs and skips
  `docs/archive/`.
- To reverse this decision, move the pages back to `docs/` and keep the redirects. The
  old URLs then point at the new flat paths.

## Governs

- `mkdocs.yml#a hand-written page lives in the directory of its nav section`

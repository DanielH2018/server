---
id: "0055"
title: Zensical Builds the Docs Site
status: Accepted
date: 2026-12-29
governs:
  - "mkdocs.yml#Zensical builds this site and reads this file in MkDocs' format"
---

# Zensical Builds the Docs Site

Zensical builds this site. It replaced MkDocs and its theme, Material for MkDocs, whose last fixes
come on 2027-05-05. The site keeps the look it had.

## Status

Accepted. The operator chose this on 2026-12-29. It supersedes in part
[This Docs Site](0001-mkdocs-site-with-generated-reference.md), which chose MkDocs Material. The
rest of that decision stands.

## Context

[The authors of Material for MkDocs](https://zensical.org/upcoming-changes/) end its fixes on
2027-05-05 and work on Zensical in its place. MkDocs 1 has had no release since 2024, and its
planned version 2 runs no existing theme or plugin.

Staying was possible. The site is static files behind a login, built only from this repository, so
an unmaintained builder is a small security risk. The cost comes later: a Python update breaks the
builder one day, and the move then happens in a hurry.

A trial build on 2026-12-29 compared the two on the real pages:

- Both wrote the same 296 HTML files, and the text of all 196 full pages was the same.
- Both wrote the same 1,498 search entries, and neither had a broken link.
- Both took about five and a half seconds.
- Zensical ran neither of the two MkDocs build hooks, and its strict mode reported no problem. The
  hooks made 1,360 links and 116 page-date footers.

The other choices were weaker. ProperDocs is a maintained copy of MkDocs, but it leaves the ending
theme in place. MaterialX is a maintained copy of the theme with one small project behind it.
Another site generator meant rebuilding the sidebar, the included tables and both hooks.

## Decision

Zensical builds the site from `mkdocs.yml`, which it reads in MkDocs' format. The theme variant is
`classic`, which is Material's look. The operator chose it over Zensical's own `modern` look.

The two build hooks are Python-Markdown extensions, `scripts/docs/_repo_links.py` and
`scripts/docs/_page_freshness.py`.

## Consequences

**Zensical drops what it does not support without a warning.** That covers a `hooks:` entry and a
plugin it does not know. A new build step is therefore a Markdown extension, and
`scripts/docs/tests/test_site_extensions.py` builds the real site to check that both extensions ran.

**The extensions need a part of Zensical that its documentation does not describe.**
`scripts/docs/_site_page.py` reads the page's path from `zensical.extensions.context`. The version is
pinned exactly in `pyproject.toml`, so a release that moves that module fails its own pull request.

**Zensical was in beta at the time of the move.** It releases about once a week, so Renovate opens
its update once a month.

**Strict mode is not the same as MkDocs' strict mode.** It also refuses a link to a missing heading.
It passes a sidebar entry that names a missing page, which `tests/repo/docs/test_mkdocs_config.py`
refuses.

**To go back,** revert the pull request that made this change. The pages themselves did not change.

## Governs

The marker at the top of `mkdocs.yml`.

---
paths:
  - "docs/**"
  - "scripts/docs/**"
  - "k8s/roles/**/CLAUDE.md"
---

# Generated docs fragments and `## At a glance` blocks

**A list needs a blank line before it, and a nested list 4 spaces of indent.** GitHub renders one
without them, and the docs site prints it as running text. An item that follows a code block or an
indented paragraph needs the blank line too
(`scripts/docs/tests/test_site_extensions.py::test_every_list_renders_as_a_list`).

**Never edit a generated part by hand. Change its source.** That covers a `docs/reference/` page, a
fragment under `docs/assets/generated/` that a page pulls in with `--8<--`, and the `## At a glance`
block of a role `CLAUDE.md`.

**A commit hook rewrites a stale fragment, value or block, and fails once.** Stage the rewritten
file and commit again. When CI says a fragment is stale, run
`uv run python scripts/docs/gen_doc_fragments.py` and commit what it writes. Read the sentence
around a rewritten number, because the hook corrects a count and never the list beside it.

**To state a number inside a sentence, add a row** to `scripts/docs/doc_values_lib/rows_hosts.py`
or `scripts/docs/doc_values_lib/rows_roles.py`, and add its doc and source to the
`regen-doc-values` hook's `files` pattern, one path per line. No test holds the pattern against the
rows, so a path it misses is checked only in CI. A value Renovate bumps gets no row, and neither
does a path the docs-refresh cron stages.

**What the docs-refresh cron stages is a closed list, and a write outside it degrades the run.**
Two paths: `docs/reference/` and `docs/assets/generated/`.
Adding a third means editing the cron's `git add` and
`scripts/lib/repo_paths.py:CRON_STAGED`, which names the same paths.

A fragment is spliced into a hand-written page and carries no date of its own, so CI checks it
and does not check the reference pages
(`test_every_committed_fragment_matches_what_the_generator_writes_now`).

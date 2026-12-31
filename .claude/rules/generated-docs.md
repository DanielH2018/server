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

The hand-written pages under `docs/` transclude their fact tables — a `--8<--` include pulling
in a file `scripts/docs/gen_doc_fragments.py` writes under `docs/assets/generated/fragments/`.
The prose stays hand-written; the tunables beside it are re-read from the tree.

**Changing one of those tunables rewrites its fragment at commit time.** The
`regen-doc-fragments` prek hook runs `gen_doc_fragments.py --fix` on any commit that touches a
source the generator reads. It rewrites the stale fragment and fails once like a formatter, so
stage the rewritten fragment and commit again. `FRAGMENTS` in that generator lists every
tunable it reads. A commit that skipped prek fails
`test_every_committed_fragment_matches_what_the_generator_writes_now` in CI; the repair is
`uv run python scripts/docs/gen_doc_fragments.py` and a commit of what it writes.

**A value stated inside a sentence is rewritten at commit time too.** A fragment is a whole
table. For one number in hand-written prose, a row under `scripts/docs/doc_values_lib/` names
the doc, a regex that captures the stated value, and a reader of the file the value comes from.
A reader that finds its value more than once in that file fails the row unless every copy
agrees. The `regen-doc-values` prek hook runs `scripts/docs/doc_values.py` on a commit that
touches a row's doc or source. It rewrites the value and fails once, so read the sentence
around it, stage the doc and commit again. The hook corrects a count, never the list written
beside it. A row whose sentence was reworded fails until the row or the sentence changes. To
add a row, add it to `scripts/docs/doc_values_lib/rows_hosts.py` or
`scripts/docs/doc_values_lib/rows_roles.py`, and add its doc and source to the hook's `files`
pattern, one path per line. No test holds the pattern against the rows: a path it misses is
checked only in CI, by `scripts/docs/tests/test_doc_values.py`. A value Renovate bumps
gets no row, and neither does a path the docs-refresh cron stages.

**A role `CLAUDE.md`'s `## At a glance` block is generated the same way, in place.**
`scripts/docs/gen_role_glance.py` writes one field set between two `generated_from` markers
under that heading: a k8s role's **Applied by** line and deploy tag, image repositories, route,
claims with the Longhorn backup tier of each, and auto-deploy stance. The prose below the
markers stays hand-written. Changing a role's defaults, templates or `containers_list` entry —
or, for a claim's tier, its StorageClass or the `longhorn-reconcile` role's
`k3s_longhorn_*_volumes` lists — moves the block. The `regen-role-glance` prek hook runs
`gen_role_glance.py --fix` on that commit. It rewrites the block and fails once like a
formatter, so stage the rewritten doc and commit again. `scripts/docs/tests/test_gen_role_glance.py` is the CI backstop for a commit that
skipped the hook. The docs-refresh cron does not run the generator: a write under
`k8s/roles/` is outside the paths the cron stages, so the run would report it as a stray write
and never publish it.

**What the cron DOES stage is a closed list, and a write outside it degrades the run.**
Two paths: `docs/reference/` and `docs/assets/generated/`.
Adding a third means editing the cron's `git add` and
`scripts/lib/repo_paths.py:CRON_STAGED`, which names the same paths. The
cron works in its own worktree, so a path written but not staged parks nothing: the run reports
it as a stray write, reads DOWN, and the next run discards it.

**Why this one gate is not left to the cron**, when a stale `docs/reference/` page is. A
reference page carries a `generated_at` banner, so a stale one announces itself on the page.
A fragment is spliced into someone else's prose and carries no stamp a reader can see, so
nothing but `test_every_committed_fragment_matches_what_the_generator_writes_now` would catch
it drifting. The asymmetry is the point, not an oversight.

One path is safe and stays safe: the docs-refresh cron regenerates before it commits, so its
own hooks pass.

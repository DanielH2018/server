# fact_status.py

`uv run python scripts/dev/fact_status.py` checks and reports on the instruction files.
`.claude/rules/facts.md` has the citation grammar and the lint rules it applies.

- `fact_status.py lint [--changed-since <ref>]` reports the citations that cannot be support
  and the prose rules above, and exits 1 on an error rule.
- `fact_status.py report` reads git and the instructions log over `--days` (30 by default).
  The window ends now, or at 00:00 UTC on the date `--until` names. It ranks every section that cites nothing by how often its doc loaded, the most-read
  first. A section with no prose is not ranked: a title, a parent whose text sits under its
  subheadings, a rule's frontmatter, or a section that holds only a `generated_from` block
  (`scripts/lib/facts/citations.py:has_prose`). The counts come from
  `.claude/logs/instructions.log` in the primary checkout and its rotated `.1`, so the span
  the report prints is usually days, not the window, and a checkout with no log ranks every
  section at 0 reads. The freshness reviewer
  (`.claude/agents/homelab-docs-freshness-reviewer.md`) reads this ranking. Next, the report
  ranks the docs delivered as a head by their `form=head` rows, which is the order a trim
  should follow. Last, it prints the instruction bytes each session loaded. `--json` prints
  the same as one object. `scripts/lib/facts/report.py` says where each count comes from.
- `fact_status.py notice --since <ref> [--head <rev>]` lists every section that cites an
  atom the diff moved, except a test whose body alone changed. The diff runs from the merge base of `<ref>` and the head to the head,
  and the head is the working tree unless `--head` names a revision. It compares the atom
  at the two ends of the diff, never against a recorded hash, so a row means the diff itself
  moved the atom. A row's kind is `moved`, `gone`, `ambiguous` or `unparsable`, and each row
  says whether the diff also edited the section's prose. `--format` takes `text`,
  `markdown`, `github`, `json` or `reread`; `scripts/dev/repo_guards.py` prints `reread`,
  which lists only the sections whose prose the branch left unchanged. The rules for each
  row and each format are on `scripts/lib/facts/notice.py:moved_sections` and
  `scripts/lib/facts/notice.py:render`. The command exits 0 with rows or without, and exits
  2 only when git cannot resolve the merge base.
- `fact_status.py mv <old> <new> [--root <dir>] [--dry-run]` rewrites the references a
  rename left behind. To fix the `removed names:` list after a move, run it once per moved
  file or directory. It rewrites the places that list reads: instruction files and live
  docs outside history and generated blocks, and full-line comments in other tracked
  files. Code and docstrings stay as they are. It refuses when `<old>` is still tracked
  or `<new>` is not. Under a moved directory it rewrites a reference only when the path
  that results is tracked, and it lists the rest as left. `--root` rewrites the Markdown
  under a directory outside the repo, such as a memory store, in place of the repo: such
  a store has no `git diff`, so run it with `--dry-run` first.
  `scripts/lib/facts/renames.py:move` has the rules.

---
paths:
  - "**/tests/**"
  - "**/test_*.py"
  - "**/conftest.py"
---

# Test layout — where a test goes, and when it is a row

`.claude/rules/python-layout.md` has the imports and the rules every new check meets.

## Tests sit in a sibling `tests/`, never beside the code

`testpaths` in `pyproject.toml` names every suite. The shapes: repo-wide guards in
`tests/`, a role's own logic under `k8s/roles/<role>/tests/` (the code stays
in `files/`, which the role ships), guards over the host packages and their components in
`hosts/tests/`, the Bash classifier in `.claude/hooks/tests/`, and `scripts/<dir>/tests/`.
`tests/repo/suite/test_testpaths_covers_every_test_file.py` enforces
it.

**A suite is grouped by subject.** A directory holds at most 40 test modules. A larger suite is
split into subject directories, named for the family its tests share
(`scripts/dev/tests/fanout/`, `findings/`), and then holds no test module beside them. A new test
goes in the group for its subject. Four rules keep a group collectable:

- A module keeps its basename when it moves, family prefix included.
- A helper that several groups import (`_fanout_fakes.py`) stays at the suite's root with a
  `conftest.py`, because pytest prepends a conftest's directory to `sys.path`. The suite's root
  is in `[tool.ty.environment] extra-paths`. A helper one group imports moves with it.
- A test module that imports another test module sits in the same group as it.
- A group takes no name that a `pythonpath` root holds, such as `lib`, `bridge` or `checks`.

The `test-modules-are-grouped-by-subject` row of `tests/repo/census_rows/test_census_rows_layout.py` enforces
the cap and the grouping, with no suite exempt.

A role test imports its own role's `files/` modules by bare name: `k8s/conftest.py`
puts that one directory on `sys.path`. A module shared across roles goes on `pythonpath`. A
role that ships a `files/*.py` with logic gets a `tests/` directory. A top-level `files/*.py`
needs a basename no other role's `files/` or `pythonpath` root uses, because a full run shares
one session; the `no-two-import-roots-share-a-module-basename` row of
`tests/repo/census_rows/test_census_rows_python.py` enforces it.

`tests/` is grouped by what a guard reads: `deploy/`, `k8s/`, `longhorn/`, `staging/`,
`services/` (one role each) and `repo/` (CI, docs and the suite's own guards). A guard over the
host packages and their components under `hosts/` goes in `hosts/tests/`. The shared modules
(`_helpers.py`, `_k8s_render.py`, `_role_census.py`) and `conftest.py` stay at the root of
`tests/`, which `pythonpath` puts in reach of `hosts/tests/` too. A new guard keeps a unique basename, since pytest names modules by basename alone.

**A one-selector, one-predicate check is a row, not a file.**

- A property of the rendered k8s manifests goes in `tests/k8s/rendered_properties/test_rendered_properties.py`,
  or in one of the `_*_property_rows.py` files beside it once that file nears the line cap.
  Extra reject and accept cases go in `more_red` and `more_green`.
- A textual census of the tracked tree goes in a `Census` row of
  `tests/repo/census_rows/test_census_rows_python.py`, `test_census_rows_text.py`,
  `test_census_rows_roles.py`, `test_census_rows_layout.py` or `test_census_rows_suite.py`.
  A rule over the test modules goes in `scripts/tests/test_census_rows_test_modules.py` or
  `test_census_rows_test_renders.py`.
- A property of a GitHub Actions workflow or action goes in a row of
  `tests/repo/census_rows/test_census_rows_workflows.py`, from the `_*_workflow_rows.py` module for its
  workflow. `tests/repo/_workflow_rows.py:judge` runs a rule over the parsed file, and
  `tests/repo/_workflow_rows.py:mutants` builds the red half as the real file with one property
  broken.
- An ordering or flag rule over an operator-only runbook's section goes in a `RunbookRule`
  row of `tests/repo/census_rows/test_runbook_rules.py`: the doc, the heading, the unit, a selector, and
  the strings it requires, the pattern it forbids or the step that must come first.
- `tests/_row_table.py` is the harness the tables share. A property over a second render is
  still a row: it passes that render as the row's `source` (`_prepull_property_rows.py`).
  One needing a long exemption list keeps its own file.
- The `a-single-predicate-check-is-a-row` row of `tests/repo/census_rows/test_census_rows_suite.py`
  refuses a module in any directory under `tests/` that reads tracked text, by a walk or by
  one file's path, and runs no code: no subprocess other than `git ls-files`, no render and
  no scratch tree, whatever its number of test functions. A call into the `renderer`
  package or `tests/k8s/rendered_properties/_property_table.py` counts as a render. A file that must stay
  one goes in that row's `allow`, with a reason naming the join or the render that keeps it.

---
paths:
  - "scripts/**"
  - "tests/**"
  - "k8s/roles/**/tests/**"
  - ".claude/hooks/**"
  - "hosts/**/*.py"
  - "evals/**"
---

# Python layout — where a module goes, and the rules a check meets

This file is what you need while placing a module, plus the rules every new check meets. Where a
test goes, and when a check is a table row, is `.claude/rules/test-layout.md`. The
long form, with the measurements and the incidents behind each rule, is
`docs/repo/python-code-organization.md`.

## Import dotted from the installed root

`scripts/` is the import root (`docs/adr/0039-scripts-is-installed-in-place.md`). In a venv
the editable install's `.pth` supplies it, and outside one the launcher's `PYTHONPATH` does.
So every import of a module under `scripts/` is dotted from the root (`from lib.git import
git`, `from dev.fanout_lib import place`, `from deploy_tools.land_lib import policy`) and needs
no insert. That holds inside a module's own directory too: `from dev import label_worktree`,
never `import label_worktree`. One file imported under two names is two module objects, so a
test that patches one leaves the other untouched.

`pythonpath` in `pyproject.toml` is a pytest setting, so pytest resolving a bare import
proves nothing about the cron or hook that runs it. It lists `scripts/` and no subdirectory of
it, so a bare sibling import fails under pytest too. The `scripts-import-their-siblings-dotted`
row of `tests/repo/census_rows/test_census_rows_layout.py` flags one.

A module that imports `host_lib`, `ci_verdict`, `builder_ci_grade`, `gh_quota` or a role module
`scripts/lib/repo_paths.py:ROLE_MODULES` lists by bare name imports `lib.host_modules` first
(`from lib import host_modules`, which ruff's `allowed-unused-imports` exempts). A module a host package copies (`shared:`)
ships under the same `lib/` path it has in the checkout and imports dotted, but keeps its own
insert of `hosts/lib/`, because the package does not ship `lib/host_modules.py`. The
`no-sys-path-change-under-scripts` row refuses every other `sys.path` change under `scripts/`,
test modules included; its `SYS_PATH_WRITERS` allow-list names each one that remains.

A test under `scripts/` imports the module it covers dotted (`from diagnostics import probe`).
A fixture beside it (`_land_fakes.py`) resolves by bare name, because pytest prepends the
test's own directory. A file a Job stages beside its siblings keeps the staged layout's bare
import, and the tests bind that name: `scripts/renderer/tests/conftest.py`
binds `changed_set` for `flux_soak.py`. Outside `scripts/`,
`scripts/tests/test_test_module_bootstraps_present.py` refuses a test module's insert that
`pythonpath` already supplies.

The subdirectories have **no `__init__.py`**: they are PEP 420 namespace packages, and adding
one changes how pytest names the test modules under them.

## Import only the areas below you

An area of `scripts/` imports only the areas below it. The order, highest first:

```text
docs | infra_map
dev
backup | home_assistant | grafana | freshrss
diagnostics
validate
deploy_tools
secrets_mgmt
renderer
lib
```

Areas on one line import none of each other. What two areas share moves down into `lib/`.
A layers contract in `[tool.importlinter]` holds the order, and test modules are exempt.
Each production import that breaks it is an `ignore_imports` entry with its reason. An entry
that matches no import fails, so a PR that removes the import deletes its entry.
`scripts/tests/test_scripts_import_direction.py` runs the contract.

Three or more flat siblings sharing a first or last `_`-word, one of them an entrypoint, go in a
`<prefix>_lib/` package beside it, as `land_lib/` does. The `module-families-live-in-a-package`
row of `tests/repo/census_rows/test_census_rows_layout.py` enforces it.

Verify a moved or new entry point by RUNNING it (`uv run python scripts/<dir>/<name>.py
--help`). The suite cannot see a missing bootstrap.

## A new check ships with a proof it can go red

Any validator, guard, health check or probe lands with a paired test: one input it must
accept, one it must reject. Without the rejecting half there is no evidence it can fail.
`scripts/validate/tests/renders/test_render_compose.py` is the worked example: name the
pair `..._is_clean` / `..._is_flagged`.

## A pure-logic fix gets a property test

A fix to a function that decides its result from its inputs alone, such as a parser, a plan, a
date window or a verdict, adds a Hypothesis property over the class of input the bug came
from. `scripts/dev/fanout_lib/brief.py:property_rule` holds the wording that fan-out briefs
and the reviewer read. The module is `test_<subject>_properties.py` beside the function's
other tests. `tests/hypothesis_profiles.py` owns every setting: PR CI draws a fixed set of
examples, and the nightly sweep a larger random one. The `property-tests-take-their-settings-from-the-profile`
row of `scripts/tests/test_census_rows_test_modules.py` refuses `derandomize=` anywhere else.

## A check that finds its subject by pattern names a member it must find

A guard that globs for its files returns an EMPTY set once they are renamed or moved, and an
`all(...)` over nothing passes. Assert non-vacuity against a frozenset of names the census must
contain, so the failure names the member that went missing. `KNOWN_CONSUMERS` in
`scripts/diagnostics/tests/probe_cli/test_probe_boundaries.py` is the worked example.

## A check that reaches over a network measures its transport first

Time each endpoint against the live source, more than once. A slow source is a design input:
make the slow fetch conditional on a cheap signal having fired, and make its failure downgrade
the diagnosis rather than the verdict.

## A check retires when its subject does

Delete a check in the PR that obsoletes it, when either holds:

- **Its subject is gone.** A check over a missing subject still passes, so green is no
  evidence it is worth keeping.
- **A census or schema check covers it.** `tests/_k8s_render.py`'s role censuses and
  `scripts/validate/render_lib/k8s.py`'s OpenAPI validation usually swallow a single-shape
  guard. Name the covering check in the PR body.

`scripts/dev/repo_guards.py --drop-candidates --cited` lists each check file under `tests/`
that cites an issue or a date and has not failed on master within its window. The list proposes candidates for these two
tests. It is not a third condition: a check that never fails can still be load-bearing.

A check that pins a skill's restatement of a tool's enum retires in the PR that makes the tool
print its own contract. Drop the check's `ENFORCED` citation in the same PR:
`tests/repo/docs/test_documented_paths_exist.py::test_every_cited_test_exists` fails on a
node id that no longer resolves.

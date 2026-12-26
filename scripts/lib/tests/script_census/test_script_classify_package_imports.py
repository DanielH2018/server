"""A module its own package imports is a library, however the package spells the import.

Three shapes read as "no automated caller in the tree" on `docs/reference/scripts.md` for
modules that cannot be run at all, because none has an `if __name__ == "__main__"` guard:

- a relative import, `from .citations import Citation` in `scripts/lib/facts/atoms.py`;
- an absolute import naming the importer's OWN package directory,
  `from fanout_lib.manifest import Batch` inside `scripts/dev/fanout_lib`, which resolves
  against `scripts/dev` and not against `scripts/`;
- a module whose only importers are its tests, `grafana_panel_report.py`.

The synthetic cases below are the red proof for each shape. `test_the_real_tree_*` is the
non-vacuity half: the census reads the tree, so a directory move or a rename can empty it.

Run: uv run pytest scripts/lib/tests/script_census/test_script_classify_package_imports.py
"""

from lib import script_classify as sc
from lib.repo_paths import SCRIPTS


def test_no_python_module_without_a_main_guard_reads_as_something_a_person_runs(
    live_verdicts,
):
    """The invariant the three shapes were each breaking, asked of the whole tree."""
    paths = sc.by_name(SCRIPTS)
    guardless = [
        name
        for name, path in paths.items()
        if name.endswith(".py") and not sc._has_main_guard(sc.file_text(path))
    ]
    assert len(guardless) > 100, (
        f"only {len(guardless)} guardless modules — the scan is empty"
    )
    runnable = {
        n: live_verdicts[n] for n in guardless if live_verdicts[n][0] != "library"
    }
    assert not runnable, (
        f"these cannot be run and are not catalogued as libraries: {runnable}"
    )

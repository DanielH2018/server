"""A Python module that cannot be run is catalogued as a library, however it is reached.

Run: uv run pytest scripts/lib/tests/script_census/test_script_classify_package_imports.py
"""

from lib import script_classify as sc
from lib.repo_paths import SCRIPTS


def test_no_python_module_without_a_main_guard_reads_as_something_a_person_runs(
    live_verdicts,
):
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


def test_an_import_credits_the_script_it_resolves_to_and_no_namesake():
    imported = sc.importers(SCRIPTS)
    assert "networking.py" in imported["route_facts"]
    assert "secret_rotation.py" not in imported.get("secrets", set()), (
        "`import secrets as pysecrets` is the stdlib, not scripts/docs/reference/secrets.py"
    )

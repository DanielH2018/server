"""No two scripts under `scripts/` share a file name."""

from pathlib import Path

from _script_files import script_files

from lib.repo_paths import SCRIPTS


def _clashes(paths: list[Path]) -> list[str]:
    """Each pair of `paths` with one basename."""
    seen: dict[str, Path] = {}
    clashes = []
    for path in paths:
        if path.name in seen:
            clashes.append(f"{seen[path.name]} and {path}")
        seen[path.name] = path
    return clashes


def test_no_two_scripts_share_a_basename():
    """Prose, unit files and the `--help` test name a script by its bare file name.

    The `no-two-import-roots-share-a-module-basename` row of
    `tests/repo/census_rows/test_census_rows_python.py` is a different rule: it forbids one
    name at two import roots, where one file shadows the other on `sys.path`.
    """
    paths = script_files(SCRIPTS)
    assert {"probe.py", "land.sh"} <= {p.name for p in paths}
    assert not _clashes(paths)


def test_the_basename_guard_flags_a_real_clash():
    clashes = _clashes(
        [
            Path("scripts/backup/common.py"),
            Path("scripts/docs/common.py"),
            Path("scripts/docs/render.py"),
        ]
    )
    assert clashes == ["scripts/backup/common.py and scripts/docs/common.py"]

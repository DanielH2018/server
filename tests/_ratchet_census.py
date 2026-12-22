"""The two ratchets themselves, and the census of the tree that feeds them.

`_ratchet.py` and `_ratchet_patches.py` hold the pure half — the allowlist parser, the two
comparisons and the patch counter. This module is the impure half that reads the working tree: the
monkeypatch counts and the copied-test counts. It sits beside the
pure module rather than inside the test module so the `--tighten` writer
(`scripts/dev/tighten_ratchets.py`) imports the SAME census the ratchet asserts on.
Importing a `test_*.py` from a script would work under pytest and nowhere else.

The reads of the merge base with `origin/master`, and the tests for all of this, stay in
`tests/repo/ratchets/test_allowlist_ratchets.py`.
"""

import subprocess
from collections.abc import Mapping
from pathlib import Path

from _helpers import REPO, is_test_file
from _ratchet import Ratchet
from _ratchet_patches import count_module_patches, first_party_module_names
from dev.duplicate_tests import duplicate_groups, tracked_test_sources
from lib.proc_testing import run

HERE = REPO / "tests" / "repo"


def run_git(*args: str) -> subprocess.CompletedProcess[str]:
    """`git` in the repo root, never raising — the caller reads `returncode`."""
    return run(["git", *args], cwd=REPO, check=False)


PATCHES = Ratchet(
    path=HERE / "monkeypatch_allowlist.txt",
    unit="monkeypatch.setattr calls on a first-party module",
    remedy=(
        "Give the module under test a seam instead — a frozen dataclass of injectable "
        "boundaries, as in scripts/deploy_tools/land_lib/tools.py with its fakes in "
        "scripts/deploy_tools/tests/_land_fakes.py."
    ),
)

COPIES = Ratchet(
    path=HERE / "copied_tests_allowlist.txt",
    unit="tests whose body is a copy of another test's",
    remedy=(
        "`uv run python scripts/dev/duplicate_tests.py` names each group. Parametrize the "
        "copies into one test, or make the shared check one census row."
    ),
)


def tracked_files(*pathspec: str) -> list[str]:
    """Every tracked path matching `pathspec` (all of them if none), repo-relative.

    `-z`, because without it git C-quotes a path holding a non-ASCII byte, a quote or a
    newline, and the quoted form names no file. Raises on a failed `git ls-files`: an empty
    list would pass every guard that asserts over it.
    """
    listed = run(
        ["git", "ls-files", "-z", "--", *pathspec], cwd=REPO, check=True
    ).stdout
    return [rel for rel in listed.split("\0") if rel]


def tracked_python_files() -> list[str]:
    """Every tracked first-party `.py` path, repo-relative.

    `git ls-files` rather than a walk, which from the repo root descends into
    `.claude/worktrees/<name>/` — see test_tracked_python_hazards.py for that incident.
    """
    return tracked_files("*.py")


def monkeypatch_counts() -> dict[str, int]:
    """Repo-relative test-module path -> its module-patch count, zeros included.

    Zeros are in the mapping so a listed file whose patches are all gone reads as "remove it"
    rather than as a path that no longer exists.
    """
    tracked = tracked_python_files()
    first_party = first_party_module_names(tracked)
    return {
        rel: count_module_patches((REPO / rel).read_text(errors="replace"), first_party)
        for rel in tracked
        if is_test_file(Path(rel))
    }


def copied_test_counts(sources: Mapping[str, str] | None = None) -> dict[str, int]:
    """Repo-relative `test_*.py` path -> how many of its tests share a body with another test.

    Zeros are in the mapping for the reason `monkeypatch_counts` gives. `sources` is each
    module's text by path, and defaults to every tracked test module.
    """
    if sources is None:
        sources = tracked_test_sources([])
    counts = dict.fromkeys(sources, 0)
    for group in duplicate_groups(sources):
        for node_id in group:
            counts[node_id.split("::", 1)[0]] += 1
    return counts

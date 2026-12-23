"""`affected_lib/table.py:select` never leaves out a module a diff can affect, over generated trees.

The oracle reads the base tree B and the head tree H directly. It lists each directory's
immediate children in both trees and shares no code with `select`'s ancestor walk. A module
the oracle names and `select` leaves out is a false green: the pull request passes without
the test its change breaks. Selecting more than the oracle is allowed. The property test
runs under the profile `tests/hypothesis_profiles.py` loads.

An index reader is affected when one of its pathspecs matches a different set of paths in
the two trees. The oracle asks `pathspec.matches` which paths those are, because
`test_affected_pathspec_properties.py` already holds that matcher against git. A module that
asked for a path is affected when the path appears, and the oracle reads the paths each row
was factored from, never the factored `Missing`.

Run: uv run pytest scripts/dev/tests/ci/test_affected_table_properties.py
"""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass

from dev.affected_lib import pathspec, table
from hypothesis import given
from hypothesis import strategies as st

# A few names make generated paths share directories, which is where the ancestor walk stops.
# `io` is a standard-library module, so a row that asked for `a/io.py` has `a` as an import root.
_NAMES = ("a", "b", "c", "io.py", "c.py")
_ELSEWHERE = "z/test_elsewhere.py"
_paths = st.lists(st.sampled_from(_NAMES), min_size=1, max_size=4).map("/".join)
_SPECS = (
    pathspec.WHOLE_INDEX,
    *map(pathspec.Spec, ("a", "a/*", "*b", "?", "b/", "c/a")),
    pathspec.Spec("", ("*b",)),
    pathspec.Spec("a", ("a/a", "*/b")),
)


def _blob(tag: str, path: str) -> str:
    return hashlib.sha1(f"{tag}:{path}".encode()).hexdigest()


def _as_tree(paths: set[str]) -> set[str]:
    """`paths` less each one another path sits under: one path cannot be a file and a directory."""
    return {path for path in paths if not any(o.startswith(f"{path}/") for o in paths)}


def _dirs(tree: Iterable[str]) -> set[str]:
    """Every directory of `tree`, root `""` included, built apart from `table.parent_dirs`.

    `select` derives both trees' directories from `parent_dirs`, so an oracle that used it
    would share any fault in it.
    """
    return {""} | {
        path.rsplit("/", depth)[0]
        for path in tree
        for depth in range(1, path.count("/") + 1)
    }


def _listing(tree: Iterable[str], directory: str) -> set[str]:
    """The names directly inside `directory`, files and directories alike."""
    prefix = f"{directory}/" if directory else ""
    return {
        path[len(prefix) :].split("/")[0] for path in tree if path.startswith(prefix)
    }


@dataclass(frozen=True)
class _Diff:
    base: frozenset[str]
    head: frozenset[str]
    blobs: dict[str, str]
    changes: list[tuple[str, str]]
    census: list[str]
    rows: table.Table
    asked: dict[str, frozenset[str]]


@st.composite
def _diffs(draw) -> _Diff:
    base = _as_tree(draw(st.sets(_paths, min_size=1, max_size=8)))
    removed = draw(st.sets(st.sampled_from(sorted(base))))
    head = _as_tree((base - removed) | draw(st.sets(_paths, max_size=5)))
    kept = sorted(base & head)
    modified = draw(st.sets(st.sampled_from(kept))) if kept else set()
    blobs = {
        path: _blob("head" if path in modified or path not in base else "base", path)
        for path in head
    }
    changes = sorted(
        [("A", path) for path in head - base]
        + [("D", path) for path in base - head]
        + [("M", path) for path in modified]
    )

    paths, dirs = sorted(base | head), sorted(_dirs(base) | _dirs(head))
    named = st.sets(st.sampled_from(paths), max_size=3) if paths else st.just(set())
    census = (
        sorted(draw(st.sets(st.sampled_from(sorted(head)), min_size=1, max_size=4)))
        if head
        else []
    )
    recorded = set(census) | draw(named)
    rows = table.Table()
    asked: dict[str, frozenset[str]] = {}
    files: dict[str, set[str]] = {module: draw(named) for module in recorded}
    # A modified or deleted path no row holds sends `select` to the whole census, which says
    # nothing about the walk, so a module outside the census reads the rest.
    files[_ELSEWHERE] = base - set().union(*files.values())
    for module in sorted(files):
        asked[module] = frozenset(
            draw(st.sets(st.sampled_from(paths + dirs[1:]), max_size=3))
        )
        row = table.Row(
            files=frozenset(files[module]),
            dirs=frozenset(draw(st.sets(st.sampled_from(dirs), max_size=1))),
            missing=table.Missing.of(asked[module]),
            tree=frozenset(
                draw(st.sets(st.sampled_from(_SPECS), max_size=2))
                if draw(st.integers(0, 2)) == 0
                else ()
            ),
        )
        current = draw(st.integers(0, 4)) > 0
        rows.put(module, row, blobs.get(module, "") if current else "0" * 40)
    return _Diff(frozenset(base), frozenset(head), blobs, changes, census, rows, asked)


def _must_select(diff: _Diff) -> set[str]:
    changed = {path for _, path in diff.changes}
    listed = {
        directory
        for directory in _dirs(diff.base) | _dirs(diff.head)
        if _listing(diff.base, directory) != _listing(diff.head, directory)
    }
    appeared = (diff.head | _dirs(diff.head)) - (diff.base | _dirs(diff.base))

    def index_listing_changed(row: table.Row) -> bool:
        return any(
            {p for p in diff.base if spec.matches(p)}
            != {p for p in diff.head if spec.matches(p)}
            for spec in row.tree
        )

    unrecorded = set(diff.census) - diff.rows.rows.keys()
    differs = {
        module
        for module in set(diff.census) - unrecorded
        if not diff.blobs[module].startswith(diff.rows.stamps[module])
    }
    return (
        unrecorded
        | differs
        | {
            module
            for module in set(diff.census) - unrecorded
            if module in changed
            or (row := diff.rows.rows[module]).files & changed
            or row.dirs & listed
            or index_listing_changed(row)
            or diff.asked[module] & appeared
        }
    )


@given(_diffs())
def test_select_runs_every_module_the_diff_can_affect(diff):
    selection = table.select(diff.rows, diff.changes, diff.census, diff.blobs)

    assert selection.full or _must_select(diff) <= set(selection.modules)


_segment = st.sampled_from(("a", "b", "json", "io", "_x", "1x", "a-b", "__init__"))
_probes = st.builds(
    lambda parts, suffix: "/".join(parts) + suffix,
    st.lists(_segment, min_size=1, max_size=4),
    st.sampled_from(("", ".py", "/__init__.py", ".md")),
)


@given(st.sets(_probes, max_size=12))
def test_factored_missing_holds_every_path_it_was_recorded_from(paths):
    missing = table.Missing.of(paths)

    assert all(path in missing for path in paths)


@given(st.sets(_probes, max_size=12), _probes.filter(lambda p: not p.endswith(".py")))
def test_factored_missing_holds_a_path_no_probe_names_only_as_recorded(paths, path):
    """Only `.py` probes expand, so an existing directory never matches through another root."""
    assert (path in table.Missing.of(paths)) == (path in paths)

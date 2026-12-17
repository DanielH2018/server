"""`affected_lib/table.py`: which test modules a diff selects, and the file the rows live in.

Every case builds its own small table, so nothing here reads the committed one except the
two that check the full-sweep paths and the committed rows against the tree.

Run: uv run pytest scripts/dev/tests/ci/test_affected_table.py
"""

import json

import pytest
from dev.affected_lib import pathspec, table

from _helpers import REPO

READER = "tests/repo/test_reader.py"
LISTER = "tests/repo/test_lister.py"
ASKER = "tests/repo/test_asker.py"
INDEXER = "tests/repo/test_indexer.py"
NARROW = "tests/repo/test_narrow.py"
GLOBBER = "tests/repo/test_globber.py"
MODULES = [READER, LISTER, ASKER, INDEXER, NARROW, GLOBBER]
TREE = [
    *MODULES,
    "docs/a.md",
    "docs/guides/b.md",
    "k8s/roles/x/defaults/main.yml",
    "lib/n.py",
]
# `json` is a standard-library module, so it marks `lib` and `tests` as import roots.
PROBES = [
    "lib/json.py",
    "lib/json/__init__.py",
    "lib/helper.py",
    "tests/json.py",
    "lib/sub",
    "docs/new.md",
]


def _row(files=(), dirs=(), missing=(), tree=()) -> table.Row:
    return table.Row(
        frozenset(files), frozenset(dirs), table.Missing.of(missing), frozenset(tree)
    )


def _blobs(paths=TREE) -> dict[str, str]:
    return {path: f"{index:040x}" for index, path in enumerate(paths)}


def _table(blobs=None) -> table.Table:
    blobs = _blobs() if blobs is None else blobs
    rows = table.Table()
    rows.put(
        READER, _row(files=[READER, "docs/a.md", "docs/guides/b.md"]), blobs[READER]
    )
    rows.put(LISTER, _row(files=[LISTER], dirs=["docs"]), blobs[LISTER])
    rows.put(
        ASKER,
        _row(files=[ASKER], missing=["k8s/roles/x/templates", "docs/conftest.py"]),
        blobs[ASKER],
    )
    rows.put(
        INDEXER, _row(files=[INDEXER], tree=[pathspec.WHOLE_INDEX]), blobs[INDEXER]
    )
    rows.put(NARROW, _row(files=[NARROW, "lib/n.py"]), blobs[NARROW])
    rows.put(
        GLOBBER,
        _row(files=[GLOBBER], tree=[pathspec.Spec("k8s/*.yml", ("k8s/roles/z/",))]),
        blobs[GLOBBER],
    )
    return rows


def _selected(changes, tree=TREE, modules=MODULES) -> list[str]:
    blobs = _blobs(tree)
    selection = table.select(_table(blobs), changes, modules, blobs)
    assert not selection.full, selection.reason
    return selection.modules


@pytest.mark.parametrize(
    ("changes", "tree", "expected"),
    [
        pytest.param(
            [("M", "docs/a.md")], TREE, [READER], id="modified-file-selects-its-readers"
        ),
        pytest.param(
            [("A", "docs/new.md")],
            [*TREE, "docs/new.md"],
            [INDEXER, LISTER],
            id="added-file-selects-the-directorys-listers-and-the-index-readers",
        ),
        pytest.param(
            [("D", "docs/a.md")],
            [p for p in TREE if p != "docs/a.md"],
            [INDEXER, LISTER, READER],
            id="deleted-file-selects-its-readers-too",
        ),
        pytest.param(
            [("A", "docs/guides/deep/new/c.md")],
            [*TREE, "docs/guides/deep/new/c.md"],
            [INDEXER],
            id="a-new-directory-reaches-no-further-up-than-the-one-it-appears-in",
        ),
        pytest.param(
            [("D", "docs/guides/b.md")],
            [p for p in TREE if p != "docs/guides/b.md"],
            [INDEXER, LISTER, READER],
            id="emptying-a-directory-removes-an-entry-from-its-parent",
        ),
        pytest.param(
            [("A", "k8s/roles/x/templates/deployment.yaml.j2")],
            [*TREE, "k8s/roles/x/templates/deployment.yaml.j2"],
            [ASKER, INDEXER],
            id="added-file-selects-a-module-that-asked-for-its-directory",
        ),
        pytest.param(
            [("A", "k8s/roles/y/defaults/main.yml")],
            [*TREE, "k8s/roles/y/defaults/main.yml"],
            [GLOBBER, INDEXER],
            id="added-file-selects-an-index-reader-whose-pathspec-matches-it",
        ),
        pytest.param(
            [("A", "k8s/roles/z/defaults/main.yml")],
            [*TREE, "k8s/roles/z/defaults/main.yml"],
            [INDEXER],
            id="added-file-an-index-readers-exclude-matches-selects-no-reader",
        ),
    ],
)
def test_a_change_selects_the_modules_whose_rows_it_touches(changes, tree, expected):
    assert _selected(changes, tree) == expected


def test_a_module_with_no_row_is_always_selected():
    new = "tests/repo/test_new.py"

    assert _selected([("M", "lib/n.py")], [*TREE, new], [*MODULES, new]) == [
        NARROW,
        new,
    ]


def test_a_module_edited_since_its_row_was_recorded_is_selected_by_that_row():
    blobs = _blobs()
    rows = _table(blobs)
    edited = blobs | {LISTER: "f" * 40, NARROW: "e" * 40}

    selection = table.select(rows, [("M", "lib/n.py")], MODULES, edited)

    assert selection.modules == [NARROW]


def test_a_module_the_diff_edits_is_selected_even_when_its_row_lacks_its_file():
    blobs = _blobs()
    rows = _table(blobs)
    rows.put(NARROW, _row(files=["lib/n.py"]), blobs[NARROW])

    assert table.select(rows, [("M", NARROW)], MODULES, blobs).modules == [NARROW]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param(
            [("M", "pyproject.toml")], "pyproject.toml decides", id="run-config"
        ),
        pytest.param(
            [("A", "docs/conftest.py")], "docs/conftest.py decides", id="a-conftest"
        ),
        pytest.param(
            [("M", "docs/unread.md")], "in no module's row", id="a-file-no-row-holds"
        ),
    ],
)
def test_the_whole_census_runs_when_the_table_cannot_answer(changes, reason):
    blobs = _blobs([*TREE, "docs/unread.md"])

    selection = table.select(_table(blobs), changes, MODULES, blobs)

    assert selection.full and selection.modules == sorted(MODULES)
    assert reason in selection.reason


def test_an_empty_table_selects_the_whole_census():
    """An added file is in no row by definition, so only the empty-table rule can answer."""
    blobs = _blobs([*TREE, "docs/new.md"])

    selection = table.select(table.Table(), [("A", "docs/new.md")], MODULES, blobs)

    assert selection.full and selection.modules == sorted(MODULES)
    assert "no rows" in selection.reason


def test_a_table_reads_back_as_it_was_written_and_stores_shared_paths_once(tmp_path):
    rows = _table()
    rows.put(LISTER, _row(files=[LISTER, "docs/a.md", "docs/guides/b.md"]), "b" * 40)
    path = tmp_path / "affected.json"

    table.dump(rows, path)
    read = table.load(path)

    assert read.rows == rows.rows and read.stamps == rows.stamps
    assert path.read_text().count('"docs/a.md"') == 1


def test_recording_the_same_rows_again_writes_the_same_bytes(tmp_path):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    rows = _table()
    rows.put(NARROW, _row(missing=PROBES), "c" * 40)

    table.dump(rows, first)
    table.dump(table.load(first), second)

    assert first.read_bytes() == second.read_bytes()


def test_import_probes_are_held_as_roots_and_names():
    missing = table.Missing.of(PROBES)

    assert missing == table.Missing(
        roots=frozenset({"lib", "tests"}),
        names=frozenset({"json", "helper"}),
        paths=frozenset({"lib/sub", "docs/new.md"}),
    )
    assert "tests/helper/__init__.py" in missing
    assert "tests/helper" not in missing
    assert "docs/other.md" not in missing


def test_an_added_file_selects_a_module_that_probed_its_name_under_another_root():
    blobs = _blobs([*TREE, "tests/helper.py"])
    rows = _table(blobs)
    rows.put(NARROW, _row(files=[NARROW], missing=PROBES), blobs[NARROW])

    selection = table.select(rows, [("A", "tests/helper.py")], MODULES, blobs)

    assert NARROW in selection.modules and not selection.full


def test_a_table_written_with_missing_as_paths_loads_factored(tmp_path):
    path = tmp_path / "affected.json"
    path.write_text(
        json.dumps(
            {
                "modules": {NARROW: "c" * 12},
                "files": [[[NARROW], [0]]],
                "dirs": [],
                "missing": [[PROBES, [0]]],
                "tree": [],
            }
        )
    )

    assert table.load(path).rows[NARROW].missing == table.Missing.of(PROBES)


def test_every_full_sweep_path_names_something_in_the_tree():
    """A renamed workflow or script would otherwise drop out of the rule without a failure."""
    tracked = table.tracked_blobs(REPO)
    lost = [
        entry
        for entry in table.FULL_SWEEP_PATHS
        if not any(
            p.startswith(entry) if entry.endswith("/") else p == entry for p in tracked
        )
    ]

    assert not lost
    assert "scripts/dev/pytest_shard.py" in table.FULL_SWEEP_PATHS


def _rows_with_a_missing_path_under_a_file(rows: table.Table, tracked) -> list[str]:
    """Modules holding a path that cannot exist while a tracked file above it does."""
    return sorted(
        module
        for module, row in rows.rows.items()
        if not set(tracked).isdisjoint(
            table.parent_dirs(row.missing.paths | row.missing.roots) | row.missing.roots
        )
    )


def test_a_missing_path_under_a_tracked_file_is_flagged():
    rows = _table()
    rows.put(NARROW, _row(missing=["lib/n.py/pyvenv.cfg"]), "0" * 40)

    assert _rows_with_a_missing_path_under_a_file(rows, TREE) == [NARROW]


def test_the_committed_table_holds_no_missing_path_under_a_tracked_file():
    """`record.py:reduce` stores the tracked file instead."""
    committed = table.load()
    stale = _rows_with_a_missing_path_under_a_file(committed, table.tracked_blobs(REPO))

    assert committed.rows
    assert not stale, (
        "re-record these rows: uv run python scripts/dev/affected_tests.py record "
        + " ".join(stale)
    )

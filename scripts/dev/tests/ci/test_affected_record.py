"""`affected_lib/record.py`: one traced module run reduced to a row, and the refresh of many.

The test that runs a real module under `strace` is in `test_affected_record_traced.py`, because
the recorder cannot trace a module that starts a tracer of its own.

Run: uv run pytest scripts/dev/tests/ci/test_affected_record.py
"""

import os
import sys

import pytest
from dev.affected_lib import pathspec, record, table, trace, traced_pytest
from dev.affected_lib.pathspec import WHOLE_INDEX, Spec
from lib.proc_testing import run

from _helpers import REPO

TRACE_TEST = "scripts/dev/tests/ci/test_affected_trace.py"
TABLE_TEST = "scripts/dev/tests/ci/test_affected_table.py"
EMPTY = table.Row(frozenset(), frozenset(), table.Missing(), frozenset())


def test_a_row_keeps_what_the_run_touched_in_the_tracked_tree(tmp_path):
    for directory in ("docs", "lib", "scripts", ".venv"):
        (tmp_path / directory).mkdir()
    root = str(tmp_path)
    touched = trace.Touched(
        reads={
            f"{root}/docs/a.md",
            f"{root}/docs",
            f"{root}/.venv/site.py",
            "/etc/hosts",
        },
        missing={
            f"{root}/docs/new.md",
            f"{root}/lib/sub/deeper/y.py",
            f"{root}/.venv/absent.py",
            f"{root}/lib/__pycache__/x.cpython-315.pyc",
            f"{root}/lib/x.abi3.so",
        },
        listed={
            1: {f"{root}/docs", f"{root}/lib", f"{root}/scripts"},
            2: {f"{root}/lib"},
        },
        root_pid=1,
    )

    row = record.reduce(
        touched,
        harness_listed={f"{root}/lib", f"{root}/scripts"},
        repo=tmp_path,
        tracked=frozenset({"docs/a.md", "docs/b.md", "lib/x.py", "scripts/s.py"}),
    )

    assert row == table.Row(
        files=frozenset({"docs/a.md"}),
        # The child's own listing of `lib` stays; the launcher's import-system one does not.
        dirs=frozenset({"docs", "lib"}),
        missing=table.Missing.of({"docs/new.md", "lib/sub/deeper/y.py"}),
        tree=frozenset(),
    )


@pytest.mark.parametrize(
    ("escaped", "kept"),
    [(r"caf\303\251.md", {"docs/café.md"}), (r"caf\351.md", set())],
)
def test_a_missing_path_is_kept_only_when_the_table_can_hold_it(
    tmp_path, escaped, kept
):
    (tmp_path / "docs").mkdir()
    log = (
        f'1 openat(AT_FDCWD<{tmp_path}>, "docs/{escaped}", O_RDONLY) = -1 ENOENT '
        "(No such file or directory)\n"
    )

    row = record.reduce(
        trace.parse([log], str(tmp_path)),
        set(),
        tmp_path,
        frozenset({"docs/a.md"}),
    )

    assert row.missing == table.Missing.of(kept)
    row_table = table.Table()
    row_table.rows[TRACE_TEST] = row
    out = tmp_path / "table.json"
    table.dump(row_table, out)
    # Python's json accepts a lone surrogate escape; prek's `check json` refuses it.
    assert "\\udc" not in out.read_text()


def test_a_path_under_a_tracked_file_is_recorded_as_that_file(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/b2_drain.py").touch()
    tracked = frozenset({TRACE_TEST, "scripts/b2_drain.py"})
    touched = trace.Touched(
        missing={
            f"{tmp_path}/scripts/b2_drain.py/conda-meta/history",
            f"{tmp_path}/scripts/b2_drain.py/pyvenv.cfg",
        }
    )

    row = record.reduce(touched, set(), tmp_path, tracked)

    assert row.missing == table.Missing.of({"scripts/b2_drain.py"})
    rows = table.Table()
    rows.rows[TRACE_TEST] = row
    rows.rows[TABLE_TEST] = table.Row(
        frozenset({"scripts/b2_drain.py"}), frozenset(), table.Missing(), frozenset()
    )
    after = frozenset({TRACE_TEST, TABLE_TEST, "scripts/b2_drain.py/x.py"})
    changes = [("D", "scripts/b2_drain.py"), ("A", "scripts/b2_drain.py/x.py")]
    selection = table.select(rows, changes, [TRACE_TEST, TABLE_TEST], after)
    assert selection.modules == [TABLE_TEST, TRACE_TEST] and not selection.full, (
        selection.reason
    )


@pytest.mark.parametrize(
    ("argv", "cwd", "tree"),
    [
        pytest.param(
            ("git", "ls-files", "-z", "--", "*.md", "docs/"),
            "",
            {Spec("*.md"), Spec("docs/")},
            id="ls-files-from-the-root-keeps-its-pathspecs",
        ),
        pytest.param(
            ("/usr/bin/git", "grep", "-l", "x", "--", "k8s/"),
            "",
            {Spec("k8s/")},
            id="grep-keeps-the-pathspecs-after-its-separator",
        ),
        pytest.param(
            ("git", "ls-files", "-z"), "", {WHOLE_INDEX}, id="no-pathspec-at-the-root"
        ),
        pytest.param(
            ("git", "ls-files", "-z", "k8s/roles"),
            "",
            {Spec("k8s/roles")},
            id="ls-files-pathspec-with-no-separator",
        ),
        pytest.param(
            ("git", "ls-files", "docs", "--", "*.md"),
            "",
            {Spec("docs"), Spec("*.md")},
            id="ls-files-pathspecs-either-side-of-the-separator",
        ),
        pytest.param(
            ("git", "ls-files", "-x", "*.md", "docs"),
            "",
            {WHOLE_INDEX},
            id="ls-files-option-that-may-take-a-value",
        ),
        pytest.param(
            ("git", "grep", "-l", "x", "docs"),
            "",
            {WHOLE_INDEX},
            id="grep-with-no-separator",
        ),
        pytest.param(
            ("git", "-C", ".", "ls-files", "--", "*.md"),
            "",
            {WHOLE_INDEX},
            id="a-relative-directory-to-change-to",
        ),
        pytest.param(
            ("git", "-C", "{repo}/docs", "ls-files", "--", "*.md"),
            "",
            {Spec("docs/*.md")},
            id="an-absolute-directory-to-change-to",
        ),
        pytest.param(
            ("git", "-C", "{repo}", "ls-files", "-z"),
            "/docs",
            {WHOLE_INDEX},
            id="changed-to-the-root",
        ),
        pytest.param(
            ("git", "ls-files", "--", "*.md"),
            "/docs",
            {Spec("docs/*.md")},
            id="started-below-root",
        ),
        pytest.param(
            ("git", "ls-files", "-z"),
            "/k8s/roles",
            {Spec("k8s/roles/")},
            id="no-pathspec-below-root",
        ),
        pytest.param(
            ("git", "ls-files", "--", "*.md"),
            "-sibling",
            {WHOLE_INDEX},
            id="started-outside-the-repository",
        ),
        pytest.param(
            ("git", "ls-files", "{repo}/k8s/roles/x/files"),
            "/k8s",
            {Spec("k8s/roles/x/files")},
            id="absolute-pathspec-in-the-repository",
        ),
        pytest.param(
            ("git", "ls-files", "/elsewhere/docs"),
            "",
            {WHOLE_INDEX},
            id="absolute-pathspec-outside-the-repository",
        ),
        pytest.param(
            (
                "git",
                "ls-files",
                "--",
                "hosts/*",
                "k8s",
                ":(exclude)hosts/*.json",
                ":!*.md",
            ),
            "",
            {
                Spec("hosts/*", ("*.md", "hosts/*.json")),
                Spec("k8s", ("*.md", "hosts/*.json")),
            },
            id="each-positive-pathspec-keeps-its-commands-excludes",
        ),
        pytest.param(
            ("git", "grep", "-l", "x", "--", ":!*tests/*", ":^*.md"),
            "",
            {Spec("", ("*.md", "*tests/*"))},
            id="only-excludes-list-the-root",
        ),
        pytest.param(
            ("git", "ls-files", "--", ":!*.md"),
            "/docs",
            {Spec("docs/", ("docs/*.md",))},
            id="only-excludes-below-root",
        ),
        pytest.param(
            ("git", "diff", "--name-only", "HEAD", "--", ":!*.md"),
            "/docs",
            {Spec("", ("docs/*.md",))},
            id="diff-with-only-excludes-below-root",
        ),
        pytest.param(
            ("git", "grep", "-l", "x", "--", "k8s", ":!/docs"),
            "",
            {WHOLE_INDEX},
            id="exclude-with-further-short-magic",
        ),
        pytest.param(
            ("git", "grep", "-l", "x", "--", "k8s", ":![ab].md"),
            "",
            {WHOLE_INDEX},
            id="exclude-the-parse-cannot-read",
        ),
        pytest.param(
            ("git", "ls-files", "--", ":(icase)*.md"),
            "",
            {WHOLE_INDEX},
            id="pathspec-magic",
        ),
        pytest.param(
            ("git", "ls-files", "--", ":(glob)k8s/**/*.yml"),
            "",
            {Spec("k8s/**.yml")},
            id="glob-magic-keeps-a-plain-pathspec-that-covers-it",
        ),
        pytest.param(
            ("git", "ls-files", "--", ":(exclude,glob)k8s/**"),
            "",
            {WHOLE_INDEX},
            id="exclude-with-glob-magic",
        ),
        pytest.param(
            ("git", "diff", "--quiet", "HEAD", "--", "a.py"),
            "",
            {Spec("a.py")},
            id="diff-keeps-the-pathspecs-after-its-separator",
        ),
        pytest.param(
            ("git", "log", "--format=%cs", "--name-only", "--", "*.md"),
            "/docs",
            {Spec("docs/*.md")},
            id="log-keeps-the-pathspecs-after-its-separator",
        ),
        pytest.param(
            ("git", "diff", "--name-only", "HEAD", "--"),
            "/docs",
            {WHOLE_INDEX},
            id="diff-with-no-pathspec-below-root",
        ),
        pytest.param(
            ("git", "log", "--follow", "--name-only", "--", "docs/a.md"),
            "",
            {WHOLE_INDEX},
            id="log-following-renames",
        ),
        pytest.param(
            ("git", "show", "--name-only", "--", "docs"),
            "",
            {WHOLE_INDEX},
            id="another-command",
        ),
        pytest.param(None, "", {WHOLE_INDEX}, id="arguments-strace-cut-short"),
    ],
)
def test_a_run_that_read_gits_index_keeps_the_pathspecs_it_read_through(
    tmp_path, argv, cwd, tree
):
    if argv is not None:
        argv = tuple(arg.format(repo=tmp_path) for arg in argv)
    touched = trace.Touched(index_reads={trace.Start(argv, f"{tmp_path}{cwd}")})

    row = record.reduce(touched, set(), tmp_path, frozenset())

    assert row.tree == tree


@pytest.mark.parametrize(
    ("argv", "cwd", "files", "tree"),
    [
        pytest.param(
            ("git", "show", "HEAD:docs/a.md"),
            "/k8s",
            {"docs/a.md"},
            {Spec("docs/a.md")},
            id="show-names-a-path-from-the-root",
        ),
        pytest.param(
            ("git", "cat-file", "-e", "HEAD:docs/new.md"),
            "",
            set(),
            {Spec("docs/new.md")},
            id="a-path-the-revision-lacks-selects-once-added",
        ),
        pytest.param(
            ("git", "grep", "-l", "x", "HEAD", "--", ":(glob)k8s/**/*.yml"),
            "",
            {"k8s/b.yml", "k8s/c/d.yml"},
            {Spec("k8s/**.yml")},
            id="grep",
        ),
        pytest.param(
            ("git", "ls-tree", "--name-only", "HEAD", "k8s/"),
            "",
            {"k8s/b.yml", "k8s/c/d.yml"},
            {Spec("k8s/")},
            id="ls-tree-with-no-separator",
        ),
        pytest.param(
            ("git", "ls-tree", "HEAD:k8s", "c"),
            "",
            {"docs/a.md", "k8s/b.yml", "k8s/c/d.yml"},
            {WHOLE_INDEX},
            id="ls-tree-of-a-subtree",
        ),
        pytest.param(
            ("git", "archive", "--format=tar", "HEAD", "--", "docs", "k8s/c"),
            "",
            {"docs/a.md", "k8s/c/d.yml"},
            {Spec("docs"), Spec("k8s/c")},
            id="archive",
        ),
        pytest.param(
            ("git", "cat-file", "--batch"),
            "",
            {"docs/a.md", "k8s/b.yml", "k8s/c/d.yml"},
            {WHOLE_INDEX},
            id="names-given-on-stdin",
        ),
        pytest.param(
            ("git", "show", "HEAD:./a.md"),
            "/docs",
            {"docs/a.md", "k8s/b.yml", "k8s/c/d.yml"},
            {WHOLE_INDEX},
            id="a-path-from-the-working-directory",
        ),
        pytest.param(
            (
                "git",
                "--no-pager",
                "-c",
                "core.quotePath=false",
                "show",
                "HEAD:docs/a.md",
            ),
            "",
            {"docs/a.md"},
            {Spec("docs/a.md")},
            id="options-before-the-subcommand",
        ),
        pytest.param(("git", "rev-parse", "HEAD"), "", set(), set(), id="no-content"),
        pytest.param(
            ("git", "-C", "/", "--no-optional-locks", "status", "--porcelain"),
            "",
            set(),
            set(),
            id="no-content-behind-options",
        ),
        pytest.param(
            ("git", "worktree", "list", "--porcelain"),
            "",
            set(),
            set(),
            id="worktree-list",
        ),
        pytest.param(
            ("git", "worktree", "add", "--detach", "/elsewhere", "HEAD"),
            "",
            {"docs/a.md", "k8s/b.yml", "k8s/c/d.yml"},
            {WHOLE_INDEX},
            id="worktree-add-checks-files-out",
        ),
        pytest.param(
            ("git", "log", "--name-only", "--", "docs"), "", set(), set(), id="history"
        ),
        pytest.param(("/usr/bin/cat", ".git/HEAD"), "", set(), set(), id="not-git"),
    ],
)
def test_a_file_git_read_at_a_revision_is_a_file_the_run_read(
    tmp_path, argv, cwd, files, tree
):
    touched = trace.Touched(head_reads={trace.Start(argv, f"{tmp_path}{cwd}")})
    tracked = frozenset({"docs/a.md", "k8s/b.yml", "k8s/c/d.yml"})

    row = record.reduce(touched, set(), tmp_path, tracked)

    assert (row.files, row.tree) == (files, tree)


def test_one_whole_index_read_outweighs_every_narrow_one(tmp_path):
    root = str(tmp_path)
    touched = trace.Touched(
        index_reads={trace.Start(("git", "ls-files", "--", "*.md"), root), None}
    )

    row = record.reduce(touched, set(), tmp_path, frozenset())

    assert row.tree == {pathspec.WHOLE_INDEX}


@pytest.mark.parametrize(
    ("filename", "harness"),
    [
        ("<frozen importlib._bootstrap_external>", True),
        ("/venv/lib/python3.15/site-packages/_pytest/pathlib.py", True),
        ("/usr/lib/python3.15/importlib/metadata/__init__.py", True),
        ("/usr/lib/python3.15/pathlib/_local.py", False),
        ("/repo/tests/repo/test_walks_the_tree.py", False),
    ],
)
def test_only_the_import_system_and_the_collector_list_as_the_harness(
    filename, harness
):
    assert traced_pytest.is_harness_frame(filename) is harness


def test_a_process_a_traced_module_starts_does_not_inherit_the_listing_log(tmp_path):
    """A child `traced_pytest.py --help` would otherwise run pytest, whose conftest glob lists every role."""
    (tmp_path / "test_child.py").write_text(
        "import os\n\n"
        "def test_child_env():\n"
        f"    assert {traced_pytest.LOG_ENV!r} not in os.environ\n"
    )
    launched = run(
        [sys.executable, traced_pytest.__file__, "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env={**os.environ, traced_pytest.LOG_ENV: str(tmp_path / "listings.log")},
    )
    assert launched.returncode == 0, launched.stdout + launched.stderr


def test_a_directory_a_test_also_listed_is_not_the_harnesss_alone():
    log = "H\t/repo/tests\nH\t/repo/scripts/lib\nT\t/repo/tests\n"

    assert traced_pytest.harness_only(log) == {"/repo/scripts/lib"}


def test_a_refresh_records_each_module_of_the_queue():
    rows = table.Table()

    recorded, refused = record.refresh(
        rows, [TRACE_TEST, TABLE_TEST], REPO, record=lambda *_: EMPTY
    )

    assert recorded == [TRACE_TEST, TABLE_TEST] and not refused
    assert set(rows.rows) == {TRACE_TEST, TABLE_TEST}


def test_a_refused_module_loses_the_row_it_had():
    rows = table.Table()
    rows.rows[TRACE_TEST] = EMPTY

    recorded, refused = record.refresh(
        rows, [TRACE_TEST], REPO, record=lambda *_: "pytest exit 1"
    )

    assert not recorded and refused == {TRACE_TEST: "pytest exit 1"}
    assert TRACE_TEST not in rows.rows

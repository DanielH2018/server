"""`notice.Tree`: what a revision held, read without the checkout the section walk is bound to.

Every fixture commits through `lib.git_testing`, so a run under prek's hook cannot write the
real repository. A test that opens a revision `Tree` closes it, because the suite turns the
`ResourceWarning` of an unwaited `cat-file` process into an error.
"""

import pytest

from lib.facts.notice import (
    Notice,
    Summary,
    Tree,
    moved_sections,
    render,
    resolve_base,
    scan,
)
from lib.git_testing import commit, git, init_repo
from lib.repo_paths import REPO

_DOC = "CLAUDE.md"


def test_the_revision_backend_finds_this_repos_docs():
    """The backend half of the notice's non-vacuity floor, read from this repository's HEAD.

    A reader that listed no docs would make every later notice empty and green. A slice that deletes
    role trees lowers this floor in the same PR.
    """
    with Tree(REPO, "HEAD") as tree:
        docs = tree.docs()
        assert len(docs) >= 75
        assert {"CLAUDE.md", "k8s/roles/home-assistant/CLAUDE.md"} <= set(docs)
        assert tree.sections("CLAUDE.md")


def _doc(*cites: str) -> str:
    return "# Top\n\n## Ports\n" + "".join(f"See `{c}`.\n" for c in cites)


def _notice(tmp_path, base: dict, head: dict) -> list[Notice]:
    """Commit ``base``, then ``head`` on top of it, and list the notice between the two."""
    repo = init_repo(tmp_path)
    old = commit(repo, "base", **base)
    new = commit(repo, "head", **head)
    return moved_sections(repo, old, new)


def _row(atom: str, form: str, kind: str, edited: bool = False) -> Notice:
    return Notice("CLAUDE.md#Ports", atom, form, kind, edited)


def test_a_content_atom_whose_value_changed_is_moved(tmp_path):
    rows = _notice(
        tmp_path,
        {_DOC: _doc("a/b.py:PORT"), "a/b.py": "PORT = 1\n"},
        {"a/b.py": "PORT = 2\n"},
    )
    assert rows == [_row("a/b.py:PORT", "symbol", "moved")]


@pytest.mark.parametrize(
    ("after", "kinds"),
    [("def test_port():\n    assert 2\n", []), ("", ["gone"])],
    ids=["body-changed", "test-deleted"],
)
def test_a_cited_test_gives_a_row_only_when_it_goes(tmp_path, after, kinds):
    before = "def test_port():\n    assert 1\n"
    base = {_DOC: _doc("a/test_b.py::test_port"), "a/test_b.py": before}
    rows = _notice(tmp_path, base, {"a/test_b.py": after})
    assert [r.kind for r in rows] == kinds


@pytest.mark.parametrize(
    ("cite", "before", "after"),
    [
        ("a/b.py:PORT", "PORT = 1\n", "PORT = 1\nHOST = 'h'\n"),
        (
            "a/b.py:port",
            'def port():\n    """One."""\n    return 1\n',
            'def port():\n    """The listen port."""\n    return 1\n',
        ),
    ],
    ids=["another-symbol", "docstring-only"],
)
def test_a_touched_file_whose_atom_did_not_change_gives_no_row(
    tmp_path, cite, before, after
):
    """What the notice exists for: the lock would flag a rehash, the notice compares ends."""
    rows = _notice(tmp_path, {_DOC: _doc(cite), "a/b.py": before}, {"a/b.py": after})
    assert rows == []


@pytest.mark.parametrize(
    "after", ["HOST = 1\n", None], ids=["symbol-removed", "file-deleted"]
)
def test_a_content_atom_that_resolves_at_the_base_only_is_gone(tmp_path, after):
    """A deleted file is tracked at the base, so its citation survives to give this row."""
    rows = _notice(
        tmp_path,
        {_DOC: _doc("a/b.py:PORT"), "a/b.py": "PORT = 1\n", "c.txt": ""},
        {"a/b.py": after},
    )
    assert rows == [_row("a/b.py:PORT", "symbol", "gone")]


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        ({"a/b.py": "PORT = 2\n"}, []),
        ({"a/b.py": None}, [_row("a/b.py", "path", "gone")]),
        ({"a/b.py": None, "a/c.py": "PORT = 1\n"}, [_row("a/b.py", "path", "gone")]),
    ],
    ids=["edited", "deleted", "renamed"],
)
def test_a_path_atom_lists_only_when_it_goes(tmp_path, head, expected):
    """A path atom hashes existence in the lock, so an edit never moves it."""
    base = {_DOC: _doc("a/b.py"), "a/b.py": "PORT = 1\n", "c.txt": ""}
    assert _notice(tmp_path, base, head) == expected


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        ({"d/e/f.py": None}, []),
        ({"d/e/f.py": None, "d/e/g.py": None}, [_row("d/e/", "path", "gone")]),
    ],
    ids=["one-file-left", "emptied"],
)
def test_a_directory_citation_is_gone_once_no_file_under_it_remains(
    tmp_path, head, expected
):
    base = {_DOC: _doc("d/e/"), "d/e/f.py": "", "d/e/g.py": "", "c.txt": ""}
    assert _notice(tmp_path, base, head) == expected


@pytest.mark.parametrize(
    ("cite", "path", "before", "after", "form"),
    [
        ("a/b.py:PORT", "a/b.py", "PORT = 1\n", "PORT = (\n", "symbol"),
        ("a/c.yml:port", "a/c.yml", "port: 1\n", "port: [\n", "yaml"),
    ],
    ids=["python", "yaml"],
)
def test_a_cited_file_that_does_not_parse_is_unparsable(
    tmp_path, cite, path, before, after, form
):
    rows = _notice(tmp_path, {_DOC: _doc(cite), path: before}, {path: after})
    assert rows == [_row(cite, form, "unparsable")]


_TWO_SECTIONS = _doc("a/b.py:PORT") + "\n## Other\nUnrelated.\n"


@pytest.mark.parametrize(
    ("doc_head", "edited"),
    [
        (_TWO_SECTIONS.replace("PORT`.", "PORT`, the listen port."), True),
        (_TWO_SECTIONS.replace("Unrelated.", "Still unrelated."), False),
    ],
    ids=["citing-section-edited", "other-section-edited"],
)
def test_prose_edited_says_whether_the_diff_changed_the_citing_section(
    tmp_path, doc_head, edited
):
    rows = _notice(
        tmp_path,
        {_DOC: _TWO_SECTIONS, "a/b.py": "PORT = 1\n"},
        {_DOC: doc_head, "a/b.py": "PORT = 2\n"},
    )
    assert rows == [_row("a/b.py:PORT", "symbol", "moved", edited)]


def _glance(port: int) -> str:
    return f"<!-- generated_from: a/b.py -->\nport {port}\n<!-- /generated_from -->\n"


@pytest.mark.parametrize(
    ("doc_base", "doc_head", "unit", "edited"),
    [
        (
            _doc("a/b.py:PORT") + _glance(1),
            _doc("a/b.py:PORT") + _glance(2),
            "CLAUDE.md#Ports",
            False,
        ),
        (
            _doc("a/b.py:PORT"),
            _doc("a/b.py:PORT").replace("## Ports", "## Listen ports"),
            "CLAUDE.md#Listen ports",
            False,
        ),
        ("# Top\n", _doc("a/b.py:PORT"), "CLAUDE.md#Ports", True),
    ],
    ids=["only-a-generated-block-changed", "heading-renamed", "section-added"],
)
def test_prose_edited_reads_hand_written_prose_only(
    tmp_path, doc_base, doc_head, unit, edited
):
    rows = _notice(
        tmp_path,
        {_DOC: doc_base, "a/b.py": "PORT = 1\n"},
        {_DOC: doc_head, "a/b.py": "PORT = 2\n"},
    )
    assert rows == [Notice(unit, "a/b.py:PORT", "symbol", "moved", edited)]


def test_the_summary_counts_every_citation_even_when_the_diff_is_empty():
    """The citation-count half of the non-vacuity floor, read from this repository's HEAD.

    An empty diff still parses every section, so the CI summary line shows how much it read.
    CI's delivery check reads a floor of 300 citations.
    Both backends must also list the same docs, or the working tree and a revision disagree.
    """
    _, summary = scan(REPO, "HEAD", "HEAD")
    assert summary.citations >= 300
    assert summary.touched == summary.changed_files == 0
    with Tree(REPO, "HEAD") as rev:
        assert Tree(REPO).docs() == rev.docs()


def _branched(tmp_path):
    """A feature branch that moves PORT and then moves it back, while master moves it too.

    Returns the repo, the fork point, the feature commit that moved PORT, and master's tip.
    """
    repo = init_repo(tmp_path)
    fork = commit(repo, "base", **{_DOC: _doc("a/b.py:PORT"), "a/b.py": "PORT = 1\n"})
    git(repo, "checkout", "-q", "-b", "feature")
    moved = commit(repo, "move", **{"a/b.py": "PORT = 2\n"})
    commit(repo, "move back", **{"a/b.py": "PORT = 1\n", "c.txt": "x\n"})
    git(repo, "checkout", "-q", "master")
    tip = commit(repo, "master moves", **{"a/b.py": "PORT = 3\n"})
    return repo, fork, moved, tip


def test_a_base_that_moved_on_after_the_fork_is_ignored(tmp_path):
    """The merge base, not master's tip, is the base: master's own move lists nothing."""
    repo, fork, _, tip = _branched(tmp_path)
    assert resolve_base(repo, "master", "feature") == fork
    assert scan(repo, fork, "feature")[0] == []
    # The other half: diffing from master's tip would have listed master's move.
    assert moved_sections(repo, tip, "feature") == [
        _row("a/b.py:PORT", "symbol", "moved")
    ]


_SUMMARY = Summary(894, 6, 41, "0123456789abcdef0123")

# Given out of order. The order every format must print is content rows by kind, moved, gone,
# ambiguous, unparsable, then path rows, and by unit within a kind.
_MIXED = [
    Notice("A.md#a", "p/gone.py", "path", "gone", False),
    Notice("B.md#b", "u/unparsable.py:X", "symbol", "unparsable", False),
    Notice("Z.md#z", "m/second.py:X", "symbol", "moved", True),
    Notice("A.md#a", "m/first.py:X", "symbol", "moved", False),
    Notice("C.md#c", "g/gone.yml:x", "yaml", "gone", False),
    Notice("D.md#d", "a/ambiguous.py:DECIDED: x", "marker", "ambiguous", False),
]


def test_reread_lists_only_the_sections_whose_prose_is_unchanged():
    lines = render(_MIXED, _SUMMARY, "reread").splitlines()
    assert lines[0].startswith("facts notice: 4 to re-read.")
    assert lines[1] == "  A.md#a: moved m/first.py:X, gone p/gone.py"
    assert not any("Z.md#z" in line for line in lines)


def _many(content: int, paths: int) -> list[Notice]:
    """``paths`` path rows first, so only the ordering can keep them below the content rows."""
    return [
        Notice(f"P.md#{i}", f"p/{i}.py", "path", "gone", False) for i in range(paths)
    ] + [
        Notice(f"C.md#{i:02}", f"c/{i}.py:X", "symbol", "moved", False)
        for i in range(content)
    ]


@pytest.mark.parametrize(
    ("rows", "shown"), [(_many(9, 3), 9), (_many(4, 1), 5)], ids=["capped", "under-cap"]
)
def test_github_format_caps_at_nine_rows(rows, shown):
    lines = render(rows, _SUMMARY, "github").splitlines()
    assert len(lines) == 1 + shown
    assert all(line.startswith("::notice") for line in lines)
    assert lines[0] == (
        "::notice::parsed 894 citations; 6 in 41 changed files; base 0123456789ab"
    )
    if shown == 9:
        assert not any(" path " in line for line in lines)
    else:
        assert lines[-1].endswith("::gone path p/0.py")

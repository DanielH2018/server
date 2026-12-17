"""`notice.Tree`: what a revision held, read without the checkout the section walk is bound to.

Every fixture commits through `lib.git_testing`, so a run under prek's hook cannot write the
real repository. A test that opens a revision `Tree` closes it, because the suite turns the
`ResourceWarning` of an unwaited `cat-file` process into an error.
"""

import json

import pytest

from lib.facts.notice import (
    MissingObject,
    Notice,
    Summary,
    Tree,
    moved_sections,
    render,
    resolve_base,
    scan,
)
from lib.git_testing import commit, git, git_out, init_repo
from lib.repo_paths import REPO

_DOC = "CLAUDE.md"
_V1 = "# Top\n\n## Ports\nSee `a/b.py:PORT`.\n"
_V2 = "# Top\n\n## Ports\nSee `a/b.py:HOST`.\n"


def test_a_revision_reads_its_own_text_and_tracked_set_not_the_checkout(tmp_path):
    repo = init_repo(tmp_path)
    old = commit(repo, "v1", **{_DOC: _V1, "a/b.py": "PORT = 1\n"})
    commit(repo, "v2", **{_DOC: _V2, "a/b.py": None})
    with Tree(repo, old) as tree:
        assert tree.text(_DOC) == _V1
        assert "a/b.py" in tree.tracked
        assert tree.text("a/b.py") == "PORT = 1\n"
    with Tree(repo, "HEAD") as tree:
        assert tree.text(_DOC) == _V2
        assert "a/b.py" not in tree.tracked


def test_the_working_tree_reads_an_uncommitted_edit(tmp_path):
    repo = init_repo(tmp_path)
    commit(repo, "v1", **{_DOC: _V1})
    (repo / _DOC).write_text(_V2)
    assert Tree(repo).text(_DOC) == _V2


def test_the_working_tree_skips_a_listed_file_missing_on_disk(tmp_path):
    repo = init_repo(tmp_path)
    commit(repo, "v1", **{_DOC: _V1, "a/b.py": "PORT = 1\n"})
    (repo / "a/b.py").unlink()
    tree = Tree(repo)
    assert "a/b.py" in tree.tracked
    assert tree.text("a/b.py") is None


@pytest.mark.parametrize("rev", ["HEAD", None], ids=["revision", "working-tree"])
def test_docs_at_every_depth_are_listed(tmp_path, rev):
    """`git ls-tree` does not glob, so a `**/CLAUDE.md` pathspec would list the root doc alone."""
    repo = init_repo(tmp_path)
    commit(
        repo,
        "docs",
        **{
            _DOC: _V1,
            "a/b/CLAUDE.md": _V1,
            "a/NOT_CLAUDE.md": _V1,
            "a/b.py": "",
            ".claude/rules/facts.md": _V1,
        },
    )
    with Tree(repo, rev) as tree:
        assert tree.docs() == [".claude/rules/facts.md", "CLAUDE.md", "a/b/CLAUDE.md"]


def test_a_path_absent_at_the_revision_reads_as_none_and_sends_no_request(tmp_path):
    """The base side of a file the PR adds: the listing answers, and `cat-file` never starts."""
    repo = init_repo(tmp_path)
    base = commit(repo, "base", **{_DOC: _V1})
    commit(repo, "add", **{"a/b.py": "PORT = 1\n"})
    with Tree(repo, base) as tree:
        assert tree.text("a/b.py") is None
        assert tree.sections("a/b.py") is None
        assert tree._batch is None


def test_a_listed_blob_the_object_store_lacks_raises(tmp_path):
    repo = init_repo(tmp_path)
    commit(repo, "v1", **{_DOC: _V1, "a/b.py": "PORT = 1\n"})
    oid = git_out(repo, "rev-parse", "HEAD:a/b.py")
    (repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
    with Tree(repo, "HEAD") as tree, pytest.raises(MissingObject, match=oid):
        tree.text("a/b.py")


def test_an_inherited_git_dir_does_not_redirect_the_reader(tmp_path, monkeypatch):
    """The hook case: `GIT_DIR` names another repository, and `repo` must still win."""
    other = init_repo(tmp_path / "other")
    commit(other, "other", **{_DOC: "# Other\n"})
    mine = init_repo(tmp_path / "mine")
    rev = commit(mine, "mine", **{_DOC: _V1, "a/b.py": "PORT = 1\n"})
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    with Tree(mine, rev) as tree:
        assert tree.text(_DOC) == _V1
        assert tree.text("a/b.py") == "PORT = 1\n"


def test_an_unchanged_doc_is_split_once_across_revisions(tmp_path):
    repo = init_repo(tmp_path)
    first = commit(repo, "v1", **{_DOC: _V1, "a/b.py": "PORT = 1\n"})
    second = commit(repo, "code only", **{"a/b.py": "PORT = 2\n"})
    third = commit(repo, "v2", **{_DOC: _V2})
    with Tree(repo, first) as a, Tree(repo, second) as b, Tree(repo, third) as c:
        split = a.sections(_DOC)
        changed = c.sections(_DOC)
        assert split is not None and changed is not None
        assert b.sections(_DOC) is split
        assert {s.key for s in split} == {"CLAUDE.md#Top", "CLAUDE.md#Ports"}
        assert [s.body for s in changed] != [s.body for s in split]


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


def test_a_citation_the_diff_did_not_touch_is_never_read(tmp_path):
    """The marker is ambiguous at both ends, so reading it at all would list a row."""
    twice = "# DECIDED: keep one\n# DECIDED: keep two\n"
    rows = _notice(
        tmp_path,
        {_DOC: _doc("a/b.py:DECIDED: keep"), "a/b.py": twice, "c.txt": "1\n"},
        {"c.txt": "2\n"},
    )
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
    "before", ["HOST = 1\n", None], ids=["symbol-added", "file-added"]
)
def test_a_content_atom_that_resolves_at_the_head_only_gives_no_row(tmp_path, before):
    base = {_DOC: _doc("a/b.py:PORT")}
    if before is not None:
        base["a/b.py"] = before
    rows = _notice(tmp_path, base, {"a/b.py": "HOST = 1\nPORT = 1\n"})
    assert rows == []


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


def test_a_marker_prefix_that_matches_twice_is_ambiguous(tmp_path):
    rows = _notice(
        tmp_path,
        {_DOC: _doc("a/b.py:DECIDED: keep"), "a/b.py": "# DECIDED: keep one\n"},
        {"a/b.py": "# DECIDED: keep one\n# DECIDED: keep two\n"},
    )
    assert rows == [_row("a/b.py:DECIDED: keep", "marker", "ambiguous")]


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


def test_each_citing_section_lists_the_atom_once(tmp_path):
    doc = _doc("a/b.py:PORT", "a/b.py:PORT") + "\n## Hosts\nSee `a/b.py:PORT`.\n"
    rows = _notice(
        tmp_path,
        {_DOC: doc, "a/b.py": "PORT = 1\n"},
        {"a/b.py": "PORT = 2\n"},
    )
    assert [r.unit for r in rows] == ["CLAUDE.md#Ports", "CLAUDE.md#Hosts"]


def test_with_no_head_the_working_tree_is_the_head(tmp_path):
    repo = init_repo(tmp_path)
    base = commit(repo, "base", **{_DOC: _doc("a/b.py:PORT"), "a/b.py": "PORT = 1\n"})
    (repo / "a/b.py").write_text("PORT = 2\n")
    assert moved_sections(repo, base) == [_row("a/b.py:PORT", "symbol", "moved")]


def test_with_no_head_a_file_deleted_without_git_rm_is_gone(tmp_path):
    """The index still lists the file, so the path rule has to read the disk, as the lock does."""
    repo = init_repo(tmp_path)
    doc = _doc("a/b.py", "a/b.py:PORT")
    base = commit(repo, "base", **{_DOC: doc, "a/b.py": "PORT = 1\n"})
    (repo / "a/b.py").unlink()
    assert moved_sections(repo, base) == [
        _row("a/b.py", "path", "gone"),
        _row("a/b.py:PORT", "symbol", "gone"),
    ]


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


def test_since_resolves_against_head_not_the_checkout(tmp_path):
    repo, fork, moved, _ = _branched(tmp_path)
    assert resolve_base(repo, "master", moved) == fork
    assert scan(repo, fork, moved)[0] == [_row("a/b.py:PORT", "symbol", "moved")]


@pytest.mark.parametrize(
    ("ref", "head"), [("nope", "HEAD"), ("HEAD", "nope")], ids=["since", "head"]
)
def test_resolve_base_is_none_for_a_ref_git_cannot_resolve(tmp_path, ref, head):
    repo = init_repo(tmp_path)
    commit(repo, "base", **{_DOC: _doc("a/b.py")})
    assert resolve_base(repo, ref, head) is None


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
_ORDER = [
    "m/first.py:X",
    "m/second.py:X",
    "g/gone.yml:x",
    "a/ambiguous.py:DECIDED: x",
    "u/unparsable.py:X",
    "p/gone.py",
]


@pytest.mark.parametrize("fmt", ["text", "markdown", "github", "json"])
def test_every_format_lists_rows_in_the_same_order(fmt):
    out = render(_MIXED, _SUMMARY, fmt)
    positions = [out.index(atom) for atom in _ORDER]
    assert positions == sorted(positions)


def test_text_ends_on_the_summary_line_and_says_whether_prose_changed():
    lines = render(_MIXED, _SUMMARY, "text").splitlines()
    assert lines[0] == "moved A.md#a m/first.py:X (prose unchanged)"
    assert lines[1] == "moved Z.md#z m/second.py:X (prose edited)"
    assert lines[-1] == (
        "parsed 894 citations; 6 in 41 changed files; base 0123456789ab"
    )


def test_json_carries_the_five_keys_and_no_summary():
    rows = json.loads(render(_MIXED, _SUMMARY, "json"))
    assert [r["atom"] for r in rows] == _ORDER
    assert rows[1] == {
        "unit": "Z.md#z",
        "atom": "m/second.py:X",
        "form": "symbol",
        "kind": "moved",
        "prose_edited": True,
    }


def test_json_is_one_compact_line():
    assert "\n" not in render(_MIXED, _SUMMARY, "json")


def test_reread_lists_only_the_sections_whose_prose_is_unchanged():
    lines = render(_MIXED, _SUMMARY, "reread").splitlines()
    assert lines[0].startswith("facts notice: 4 to re-read.")
    assert lines[1] == "  A.md#a: moved m/first.py:X, gone p/gone.py"
    assert not any("Z.md#z" in line for line in lines)


def test_reread_is_empty_when_every_row_was_edited():
    edited = [Notice("Z.md#z", "m/second.py:X", "symbol", "moved", True)]
    assert render(edited, _SUMMARY, "reread") == ""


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


def test_github_format_escapes_properties_and_messages():
    row = Notice("CLAUDE.md#100% done, a: b", "a\nb.py:X", "symbol", "moved", False)
    line = render([row], _SUMMARY, "github").splitlines()[1]
    assert (
        line
        == "::notice title=CLAUDE.md#100%25 done%2C a%3A b::moved symbol a%0Ab.py:X"
    )


def test_an_unknown_format_raises():
    with pytest.raises(ValueError, match="unknown notice format"):
        render([], _SUMMARY, "yaml")

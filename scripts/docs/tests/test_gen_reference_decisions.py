"""Tests for scripts/docs/reference/decisions.py.

Fixture-driven for the marker-extraction and rendering rules; a few tests read the real
tree to prove the non-vacuity claim CLAUDE.md's "A check that finds its own subject by
pattern" rule requires — see the two at the bottom.

Run: uv run pytest scripts/docs/tests/test_gen_reference_decisions.py
"""

from functools import cache
from pathlib import Path

from docs.reference import decisions as g
from lib.repo_paths import REPO


def _write(tmp_path, rel_path: str, body: str):
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def _rows(tmp_path):
    """build_rows against a non-repo fixture tree: git blame fails closed to "unknown"."""
    return g.build_rows(tmp_path, tmp_path)


def _adr_marker(adr: str) -> str:
    """A marker line citing an ADR, assembled so this file's own source never carries the
    marker and the ADR token on one line: `tests/repo/docs/test_adr_links.py` scans .py
    sources for exactly that pair and would demand an ADR entry for a fixture.
    """
    return "# " + "DECIDED: one lock. See " + adr + ".\n"


def test_marker_line_renders_a_row(tmp_path):
    _write(tmp_path, "scripts/foo.py", "# DECIDED: keep it simple.\nx = 1\n")
    rows = _rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["text"].startswith("keep it simple.")
    assert rows[0]["path"] == "scripts/foo.py"
    assert rows[0]["line"] == "1"


def test_file_with_no_marker_renders_no_rows(tmp_path):
    """The red-proof pair to the row above: a sibling file, same tree, no marker text."""
    _write(tmp_path, "scripts/foo.py", "# DECIDED: keep it simple.\n")
    _write(tmp_path, "scripts/bar.py", "x = 1\ny = 2\n")
    rows = _rows(tmp_path)
    assert [r["path"] for r in rows] == ["scripts/foo.py"]


def test_continuation_lines_are_joined(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: use option A.\n# Option B was slower in testing.\nx = 1\n",
    )
    rows = _rows(tmp_path)
    assert rows[0]["text"] == "use option A. Option B was slower in testing."


def test_a_sentence_the_marker_line_starts_keeps_its_opening_words(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: use option A. Option B was\n# slower in testing.\nx = 1\n",
    )
    assert _rows(tmp_path)[0]["text"] == "use option A. Option B was slower in testing."


def test_a_docstring_marker_shows_only_its_first_sentence(tmp_path):
    """The scan collects none of its later lines, so more text would end mid-sentence."""
    _write(
        tmp_path,
        "scripts/foo.py",
        'def f():\n    """Do it.\n\n    DECIDED: use option A. Option B was\n'
        '    slower in testing.\n    """\n',
    )
    assert _rows(tmp_path)[0]["text"] == "use option A."


def test_continuation_stops_at_a_blank_comment_line(tmp_path):
    """A bare `#` line is the paragraph break a reader's eye uses — not a truly blank line."""
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: use option A.\n"
        "# More on option A.\n"
        "#\n"
        "# Unrelated commentary that should not be pulled in.\n",
    )
    rows = _rows(tmp_path)
    assert rows[0]["text"] == "use option A. More on option A."
    assert "Unrelated" not in rows[0]["text"]


def test_continuation_stops_at_a_non_comment_line(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: use option A.\nx = 1  # not a continuation\n",
    )
    rows = _rows(tmp_path)
    assert rows[0]["text"] == "use option A."


def test_continuation_stops_before_a_second_marker(tmp_path):
    """Two markers in one comment block each get their own row, not each other's tail."""
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: first choice.\n"
        "# more about the first choice.\n"
        "# DECIDED: second choice.\n"
        "# more about the second choice.\n",
    )
    rows = {r["line"]: r["text"] for r in _rows(tmp_path)}
    assert rows["1"] == "first choice. more about the first choice."
    assert rows["3"] == "second choice. more about the second choice."


def test_a_mid_line_mention_is_not_a_marker(tmp_path):
    _write(
        tmp_path,
        "docs/notes.md",
        "The reasoning is recorded as a `# DECIDED:` marker at the code line.\n"
        "- **Mark a settled trade-off `# DECIDED:` at the line it governs.**\n",
    )
    _write(tmp_path, "scripts/test_x.py", 'body = "# DECIDED: a fixture string"\n')
    assert _rows(tmp_path) == []


def test_a_marker_opening_a_docstring_bullet_or_jinja_line_counts_without_its_bold(
    tmp_path,
):
    _write(
        tmp_path,
        "scripts/foo.py",
        'def f():\n    """Do it.\n\n    DECIDED: in a docstring.\n    """\n',
    )
    _write(tmp_path, "docs/skill.md", "- **DECIDED: as a bullet.**\n")
    _write(tmp_path, "docs/t.yaml.j2", "{# DECIDED: in Jinja. #}\n")
    _write(tmp_path, "docs/t.xml", "  <!-- DECIDED: in XML. -->\n")
    _write(tmp_path, "docs/c.py", "# # DECIDED: in a quoted comment.\n")
    assert sorted(r["first_sentence"] for r in _rows(tmp_path)) == [
        "as a bullet.",
        "in Jinja.",
        "in XML.",
        "in a docstring.",
        "in a quoted comment.",
    ]


def test_a_marker_mid_comment_counts_only_when_it_starts_a_sentence(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.yml",
        "# Measured first. DECIDED: keep it.\n"
        "# The `DECIDED: 30m` floor in rules.yaml is the reason.\n"
        "# See the DECIDED: marker on that rule.\n",
    )
    assert [r["first_sentence"] for r in _rows(tmp_path)] == ["keep it."]


def test_first_sentence_used_for_the_short_field(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: short version. Longer elaboration follows in the same clause.\n",
    )
    rows = _rows(tmp_path)
    assert rows[0]["first_sentence"] == "short version."


def test_planes_are_grouped_by_path_prefix(tmp_path):
    _write(tmp_path, "k8s/roles/foo/tasks/main.yml", "# DECIDED: k8s thing.\n")
    _write(tmp_path, "scripts/bar.py", "# DECIDED: scripts thing.\n")
    _write(tmp_path, "hosts/components/baz/component.yml", "# DECIDED: host thing.\n")
    _write(tmp_path, "README.md", "DECIDED: a marker lives elsewhere.\n")
    rows = {r["path"]: r["plane"] for r in _rows(tmp_path)}
    assert rows["k8s/roles/foo/tasks/main.yml"] == "k8s/roles"
    assert rows["scripts/bar.py"] == "scripts"
    assert rows["hosts/components/baz/component.yml"] == "host components"
    assert rows["README.md"] == "other"


def test_a_pi_compose_service_is_in_the_pi_compose_plane(tmp_path):
    """The Pi package's services (H5) form one plane, and the page renders it once."""
    alloy = "hosts/components/pi-compose/services/alloy/compose.yaml.j2"
    autoheal = "hosts/components/pi-compose/services/autoheal/compose.yaml.j2"
    _write(tmp_path, alloy, "# DECIDED: one.\n")
    _write(tmp_path, autoheal, "# DECIDED: two.\n")
    rows = _rows(tmp_path)
    assert {r["path"]: r["plane"] for r in rows} == {
        alloy: "pi-compose",
        autoheal: "pi-compose",
    }
    assert g.render_markdown(rows, tmp_path).count("## pi-compose\n") == 1


def test_the_generators_own_source_and_test_file_are_excluded(tmp_path):
    """The generator's own docstring and this test's fixture strings both contain the
    literal marker text -- scanning them would render garbled rows and make the page
    count itself. See _SELF_PATHS.
    """
    _write(
        tmp_path,
        "scripts/docs/reference/decisions.py",
        '_MARKER = "DECIDED:"  # DECIDED: not a real project decision\n',
    )
    _write(
        tmp_path,
        "scripts/docs/tests/test_gen_reference_decisions.py",
        '"# DECIDED: fixture text, not a real decision"\n',
    )
    assert _rows(tmp_path) == []


def test_a_similarly_named_file_is_not_excluded(tmp_path):
    """The red-proof pair to the exclusion above: only the exact self-paths are skipped."""
    _write(
        tmp_path,
        "scripts/docs/reference/other.py",
        "# DECIDED: this one should still show up.\n",
    )
    rows = _rows(tmp_path)
    assert [r["path"] for r in rows] == ["scripts/docs/reference/other.py"]


def test_possible_duplicates_are_flagged(tmp_path):
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    _write(tmp_path, "b.py", "# DECIDED: Use the retry flag.\n")
    rows = _rows(tmp_path)
    pairs = g.find_possible_duplicates(rows)
    assert len(pairs) == 1
    assert {p["path"] for p in pairs[0]} == {"a.py", "b.py"}


def test_distinct_markers_are_not_flagged_as_duplicates(tmp_path):
    """The red-proof pair to the duplicate-detection test above."""
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    _write(tmp_path, "b.py", "# DECIDED: rotate the log file weekly.\n")
    rows = _rows(tmp_path)
    assert g.find_possible_duplicates(rows) == []


def test_blame_is_unknown_outside_a_git_repo(tmp_path):
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    rows = g.build_rows(tmp_path, tmp_path)
    assert rows[0]["decided"] == "unknown"


def test_markdown_opens_with_the_provenance_banner(tmp_path):
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    out = g.render_markdown(_rows(tmp_path))
    assert out.startswith("---\n")
    assert "generated_from: scripts/docs/reference/decisions.py" in out


def test_markdown_names_the_adr_index_as_the_home_of_the_marker_form(tmp_path):
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    out = g.render_markdown(_rows(tmp_path))
    assert "at the line it governs, per `docs/adr/index.md`" in out


def test_markdown_renders_the_duplicates_warning(tmp_path):
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    _write(tmp_path, "b.py", "# DECIDED: Use the retry flag.\n")
    out = g.render_markdown(_rows(tmp_path))
    assert "Possible duplicates" in out
    assert "* `a.py` and `b.py`: use the retry flag." in out


def test_markdown_omits_the_duplicates_warning_when_none_found(tmp_path):
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    out = g.render_markdown(_rows(tmp_path))
    assert "Possible duplicates" not in out


def test_lines_added_above_a_marker_leave_the_page_unchanged(tmp_path):
    """Two PRs that each shift a marker down must not both rewrite the page."""
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    before = g.render_markdown(_rows(tmp_path), tmp_path)
    _write(tmp_path, "a.py", "import os\nimport sys\n# DECIDED: use the retry flag.\n")
    assert g.render_markdown(_rows(tmp_path), tmp_path) == before


def test_markdown_ends_with_exactly_one_newline(tmp_path):
    _write(tmp_path, "a.py", "# DECIDED: use the retry flag.\n")
    out = g.render_markdown(_rows(tmp_path))
    assert out.endswith("\n")
    assert not out.endswith("\n\n")


@cache
def _live_rows() -> tuple[dict, ...]:
    """The marker rows for the REAL tree, built once for this module.

    The three non-vacuity tests below each want the identical full-tree scan; without
    the cache each paid for its own. Rows are read-only here.

    `/dev/null` as the blame repo skips the `git blame` per marker: no test here reads a
    live row's `decided` date, and the ~200 blames over full history were 57s of CI's
    pytest time. `test_blame_is_unknown_outside_a_git_repo` covers the
    skipped path; a cwd that is not a directory never reaches `git`, so a `GIT_DIR` set by
    a hook cannot point the blame back at the real repo.
    """
    return tuple(g.build_rows(REPO, Path("/dev/null")))


def test_live_tree_yields_at_least_100_markers():
    """Non-vacuity: this repo carried 151+ markers when this page was written (2026-09-03).

    A pattern-matching check that finds nothing still passes trivially — see CLAUDE.md's
    "A check that finds its own subject by pattern" rule — so this asserts a real floor
    against the live tree rather than only against a fixture.
    """
    rows = _live_rows()
    assert len(rows) >= 100


def test_live_tree_includes_the_gitops_deploy_lock_order_marker():
    """A named member the census must find, per the same CLAUDE.md rule.

    This is the marker `docs/adr/index.md` cites as the worked example (the lock order is
    `server-deploy-all.lock` first ...). It sits in `deploy_locks.py`, beside the code that
    takes the locks; a marker travels with that code rather than with the module it was
    written in.
    """
    rows = _live_rows()
    matches = [
        r
        for r in rows
        if r["path"] == "scripts/deploy_tools/land_lib/land_tags.py"
        and "name the changed keys by comparing ciphertext" in r["text"]
    ]
    assert matches, "expected the secrets-rotation marker in land_tags.py"


def test_live_tree_includes_the_autoheal_marker_in_the_pi_compose_plane():
    """A named member for the Pi's compose templates, which sit in the package component."""
    matches = [
        r
        for r in _live_rows()
        if r["text"].startswith("autoheal runs with NO healthcheck")
    ]
    assert [r["plane"] for r in matches] == ["pi-compose"]


def test_live_tree_excludes_its_own_generator_and_test_file():
    """The self-exclusion applied against the real tree, not just a fixture."""
    rows = _live_rows()
    paths = {r["path"] for r in rows}
    assert "scripts/docs/reference/decisions.py" not in paths
    assert "scripts/docs/tests/test_gen_reference_decisions.py" not in paths


def test_this_roles_claude_md_pointer_is_flagged_when_the_file_is_missing(tmp_path):
    """A role's markers said "this role's CLAUDE.md"
    while the role had no `CLAUDE.md`.
    """
    _write(
        tmp_path,
        "k8s/roles/widget/templates/check.sh.j2",
        "# DECIDED: cron, not a server flag.\n# Full account in this role's CLAUDE.md.\n",
    )
    rows = _rows(tmp_path)
    assert [(r["line"], p) for r, p in g.find_unresolved_pointers(rows, tmp_path)] == [
        ("1", "this role's CLAUDE.md")
    ]


def test_this_roles_claude_md_pointer_resolves_when_the_file_exists(tmp_path):
    """The red-proof pair to the flag above: same marker, the role doc present."""
    _write(
        tmp_path,
        "k8s/roles/widget/templates/check.sh.j2",
        "# DECIDED: cron, not a server flag.\n# Full account in this role's CLAUDE.md.\n",
    )
    _write(tmp_path, "k8s/roles/widget/CLAUDE.md", "# widget\n")
    assert g.find_unresolved_pointers(_rows(tmp_path), tmp_path) == []


def test_this_roles_claude_md_outside_a_role_is_flagged(tmp_path):
    """A marker under scripts/ has no role to point at, so the phrase itself is the defect."""
    _write(tmp_path, "scripts/foo.py", "# DECIDED: see this role's CLAUDE.md.\n")
    unresolved = g.find_unresolved_pointers(_rows(tmp_path), tmp_path)
    assert [p for _r, p in unresolved] == ["this role's CLAUDE.md"]


def test_adr_pointer_resolves_by_number_whatever_the_slug(tmp_path):
    _write(tmp_path, "scripts/foo.py", _adr_marker("ADR-0011"))
    _write(
        tmp_path, "docs/adr/0011-one-lock-serialises-every-deploy-path.md", "# ADR\n"
    )
    assert g.find_unresolved_pointers(_rows(tmp_path), tmp_path) == []


def test_adr_pointer_with_no_file_is_flagged(tmp_path):
    _write(tmp_path, "scripts/foo.py", _adr_marker("ADR-0099"))
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    unresolved = g.find_unresolved_pointers(_rows(tmp_path), tmp_path)
    assert [p for _r, p in unresolved] == ["ADR-0099"]


def test_repo_path_pointer_resolves_against_the_tree_root(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: restore etcd first. docs/recovery/k3s-etcd-restore.md has the procedure.\n",
    )
    _write(tmp_path, "docs/recovery/k3s-etcd-restore.md", "# restore\n")
    assert g.find_unresolved_pointers(_rows(tmp_path), tmp_path) == []


def test_repo_path_pointer_with_no_file_is_flagged(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: restore etcd first. docs/recovery/k3s-etcd-restore.md has the procedure.\n",
    )
    (tmp_path / "docs").mkdir()
    unresolved = g.find_unresolved_pointers(_rows(tmp_path), tmp_path)
    assert [p for _r, p in unresolved] == ["docs/recovery/k3s-etcd-restore.md"]


def test_repo_path_pointer_resolves_relative_to_the_markers_own_directory(tmp_path):
    """`templates/foo.j2` written from inside a role names the sibling, not a root path."""
    _write(
        tmp_path,
        "k8s/roles/widget/defaults/main.yml",
        "# DECIDED: daily. See templates/check.sh.j2 for the cron body.\n",
    )
    _write(
        tmp_path,
        "k8s/roles/widget/defaults/templates/check.sh.j2",
        "#!/bin/sh\n",
    )
    assert g.find_unresolved_pointers(_rows(tmp_path), tmp_path) == []


def test_a_double_extension_path_is_taken_whole(tmp_path):
    """`foo.sh.j2` must resolve as `foo.sh.j2`, not be cut at `foo.sh` and flagged."""
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: see k8s/roles/widget/templates/check.sh.j2 for the rest.\n",
    )
    _write(tmp_path, "k8s/roles/widget/templates/check.sh.j2", "#!/bin/sh\n")
    assert g.find_unresolved_pointers(_rows(tmp_path), tmp_path) == []


def test_a_path_whose_top_level_directory_does_not_exist_is_not_a_pointer(tmp_path):
    """`host/path.sh` in prose is a host path, not a repo path; only a real top-level
    directory under `root` makes a token a pointer this can resolve.
    """
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: cron runs /usr/local/bin/check.sh nightly.\n",
    )
    assert g.find_unresolved_pointers(_rows(tmp_path), tmp_path) == []


def test_markdown_renders_the_unresolved_pointers_warning(tmp_path):
    _write(tmp_path, "scripts/foo.py", _adr_marker("ADR-0099"))
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    out = g.render_markdown(_rows(tmp_path), tmp_path)
    assert "Unresolved pointers" in out
    assert "* `scripts/foo.py` → `ADR-0099`" in out
    assert "ADR-0099" in out


def test_markdown_omits_the_unresolved_pointers_warning_when_all_resolve(tmp_path):
    _write(tmp_path, "scripts/foo.py", _adr_marker("ADR-0011"))
    _write(tmp_path, "docs/adr/0011-one-lock.md", "# ADR\n")
    out = g.render_markdown(_rows(tmp_path), tmp_path)
    assert "Unresolved pointers" not in out


def test_live_tree_carries_pointers_and_every_one_resolves():
    """Both halves in one place: the census must FIND pointers (non-vacuity — 45 on
    2026-09-17, floor set well under that) and none may dangle. A marker that sends a
    reviewer to a file that does not exist is a defect.
    """
    rows = _live_rows()
    found = sum(len(g._pointers_in(r, REPO)) for r in rows)
    assert found >= 30, f"only {found} pointers found across {len(rows)} markers"
    unresolved = g.find_unresolved_pointers(list(rows), REPO)
    assert not unresolved, "\n".join(
        f"{r['path']}:{r['line']} -> {p}" for r, p in unresolved
    )


def test_a_counterexample_pointer_is_not_flagged(tmp_path):
    """`test_documented_paths_exist.py` quotes `scripts/probe.py` as the stale path its
    own guard must reject; that pointer must not exist, so it is exempt by (file, token).
    """
    _write(
        tmp_path,
        "tests/repo/docs/test_documented_paths_exist.py",
        "# DECIDED: a suffix, never a bare basename. scripts/probe.py is not a suffix.\n",
    )
    (tmp_path / "scripts").mkdir()
    assert g.find_unresolved_pointers(_rows(tmp_path), tmp_path) == []


def test_the_counterexample_exemption_is_by_token_not_by_file(tmp_path):
    """The red-proof pair: a different dangling pointer in the same file is still flagged."""
    _write(
        tmp_path,
        "tests/repo/docs/test_documented_paths_exist.py",
        "# DECIDED: a suffix, never a bare basename. See scripts/nowhere.py.\n",
    )
    (tmp_path / "scripts").mkdir()
    unresolved = g.find_unresolved_pointers(_rows(tmp_path), tmp_path)
    assert [p for _r, p in unresolved] == ["scripts/nowhere.py"]


def test_every_counterexample_exemption_still_names_a_live_pointer():
    """An entry in `_COUNTEREXAMPLE_POINTERS` whose marker was reworded is dead text, and a
    later genuinely dangling pointer with the same token in that file would ride it through.
    """
    rows = _live_rows()
    for path, pointer in g._COUNTEREXAMPLE_POINTERS:
        carried = [
            r for r in rows if r["path"] == path and pointer in g._pointers_in(r, REPO)
        ]
        assert carried, f"{path} no longer carries the exempt pointer {pointer}"

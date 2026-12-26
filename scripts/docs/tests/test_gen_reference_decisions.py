"""Tests for scripts/docs/reference/decisions.py.

Fixture-driven for the marker-extraction rules; the last test reads the real tree.

Run: uv run pytest scripts/docs/tests/test_gen_reference_decisions.py
"""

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


def test_continuation_lines_are_joined(tmp_path):
    """The second sentence starts on the marker line, and its opening words must stay."""
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: use option A. Option B was\n# slower in testing.\nx = 1\n",
    )
    assert _rows(tmp_path)[0]["text"] == "use option A. Option B was slower in testing."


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


def test_adr_pointer_with_no_file_is_flagged(tmp_path):
    _write(tmp_path, "scripts/foo.py", _adr_marker("ADR-0099"))
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    unresolved = g.find_unresolved_pointers(_rows(tmp_path), tmp_path)
    assert [p for _r, p in unresolved] == ["ADR-0099"]


def test_repo_path_pointer_with_no_file_is_flagged(tmp_path):
    _write(
        tmp_path,
        "scripts/foo.py",
        "# DECIDED: restore etcd first. docs/recovery/k3s-etcd-restore.md has the procedure.\n",
    )
    (tmp_path / "docs").mkdir()
    unresolved = g.find_unresolved_pointers(_rows(tmp_path), tmp_path)
    assert [p for _r, p in unresolved] == ["docs/recovery/k3s-etcd-restore.md"]


def test_live_tree_carries_pointers_and_every_one_resolves():
    """The census must find pointers, and none may dangle."""
    # `/dev/null` as the blame repo skips one slow `git blame` per marker.
    rows = g.build_rows(REPO, Path("/dev/null"))
    found = sum(len(g._pointers_in(r, REPO)) for r in rows)
    assert found >= 30, f"only {found} pointers found across {len(rows)} markers"
    unresolved = g.find_unresolved_pointers(rows, REPO)
    assert not unresolved, "\n".join(
        f"{r['path']}:{r['line']} -> {p}" for r, p in unresolved
    )

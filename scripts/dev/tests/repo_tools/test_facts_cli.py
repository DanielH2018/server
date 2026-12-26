"""fact_status.py: exit codes and the text a CI failure prints."""

import json

import pytest

from dev.fact_status import main
from lib.git_testing import git, init_repo


def _repo(tmp_path):
    init_repo(tmp_path)
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "m.py").write_text("LIMIT = 85\nOTHER = 1\n")
    (tmp_path / "CLAUDE.md").write_text(
        "## Gate\n`t/m.py:LIMIT` bounds it.\n\n## Style\nwhy, not what.\n"
    )
    (tmp_path / "docs").mkdir()
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "i", "--no-gpg-sign")
    return tmp_path


def test_lint_changed_since_scopes_to_edited_sections(tmp_path, capsys):
    repo = _repo(tmp_path)
    (repo / "CLAUDE.md").write_text(
        "## Gate\n`t/m.py:LIMIT` bounds it.\n\n## Style\nsee `t/m.py:3`\n"
    )
    assert main(["lint", "--repo", str(repo), "--changed-since", "HEAD"]) == 1
    out = capsys.readouterr().out
    assert "CLAUDE.md#Style" in out and "CLAUDE.md#Gate" not in out
    assert out.splitlines()[-1].startswith("fix: docs/claude/fact-status.md")


def test_lint_warning_only_exits_zero_without_the_fix_pointer(tmp_path, capsys):
    repo = _repo(tmp_path)
    (repo / "t" / "test_m.py").write_text("def test_a():\n    pass\n")
    git(repo, "add", "-A")
    (repo / "CLAUDE.md").write_text("## Gate\n`t/test_m.py::test_a` pins it.\n")
    assert main(["lint", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "1 warning" and "one-way-test" in out
    assert "fix:" not in out


def test_notice_exits_zero_with_rows_and_with_an_unparsable_row(tmp_path, capsys):
    """A row is a notice, never a failure: the exit code carries no finding."""
    repo = _repo(tmp_path)
    (repo / "t" / "m.py").write_text("LIMIT = 90\nOTHER = 1\n")
    git(repo, "commit", "-qam", "move", "--no-gpg-sign")
    args = ["notice", "--repo", str(repo), "--since", "HEAD~1", "--head", "HEAD"]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "moved CLAUDE.md#Gate t/m.py:LIMIT (prose unchanged)" in out
    (repo / "t" / "m.py").write_text("LIMIT = (\n")
    assert main(["notice", "--repo", str(repo), "--since", "HEAD"]) == 0
    assert "unparsable CLAUDE.md#Gate t/m.py:LIMIT" in capsys.readouterr().out


def test_notice_with_an_unresolvable_ref_exits_2(tmp_path, capsys):
    repo = _repo(tmp_path)
    assert main(["notice", "--repo", str(repo), "--since", "origin/nope"]) == 2
    assert "no merge base of 'origin/nope'" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("text", "moved CLAUDE.md#Gate t/m.py:LIMIT (prose unchanged)"),
        ("markdown", "| moved | symbol | CLAUDE.md#Gate | `t/m.py:LIMIT` | no |"),
        ("github", "::notice title=CLAUDE.md#Gate::moved symbol t/m.py:LIMIT"),
        ("json", '"kind": "moved"'),
        ("reread", "  CLAUDE.md#Gate: moved t/m.py:LIMIT"),
    ],
)
def test_notice_format_reaches_the_renderer(tmp_path, capsys, fmt, expected):
    repo = _repo(tmp_path)
    (repo / "t" / "m.py").write_text("LIMIT = 90\nOTHER = 1\n")
    assert (
        main(["notice", "--repo", str(repo), "--since", "HEAD", "--format", fmt]) == 0
    )
    out = capsys.readouterr().out
    assert expected in out
    if fmt == "json":
        assert json.loads(out)[0]["atom"] == "t/m.py:LIMIT"

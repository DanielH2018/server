"""fact_status.py: exit codes and the text a CI failure prints."""

from dev.fact_status import main
from lib.git_testing import git, init_repo


def _repo(tmp_path):
    init_repo(tmp_path)
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "m.py").write_text("LIMIT = 85\nOTHER = 1\n")
    (tmp_path / "CLAUDE.md").write_text(
        "## Gate\n`t/m.py:LIMIT` bounds it.\n\n## Style\nwhy, not what.\n"
    )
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
    defaults = repo / "k8s" / "roles" / "app" / "defaults" / "main.yml"
    defaults.parent.mkdir(parents=True)
    defaults.write_text("app_k8s_image: ghcr.io/example/app:v2.0.0\n")
    git(repo, "add", "-A")
    (repo / "CLAUDE.md").write_text("## Gate\n`ghcr.io/example/app:v1.0.0` runs.\n")
    assert main(["lint", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "1 warning" and "version-as-fact" in out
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
    assert main([*args, "--format", "github"]) == 0
    annotation = "::notice title=CLAUDE.md#Gate::moved symbol t/m.py:LIMIT"
    assert annotation in capsys.readouterr().out
    (repo / "t" / "m.py").write_text("LIMIT = (\n")
    assert main(["notice", "--repo", str(repo), "--since", "HEAD"]) == 0
    assert "unparsable CLAUDE.md#Gate t/m.py:LIMIT" in capsys.readouterr().out


def test_notice_with_an_unresolvable_ref_exits_2(tmp_path, capsys):
    repo = _repo(tmp_path)
    assert main(["notice", "--repo", str(repo), "--since", "origin/nope"]) == 2
    assert "no merge base of 'origin/nope'" in capsys.readouterr().err

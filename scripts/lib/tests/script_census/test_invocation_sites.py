"""Each reader below is a (accept, reject) pair, per the repo-root CLAUDE.md rule that a new
check ships with proof it can go RED: one fixture it must find, one it must NOT find, so a
reader that silently stopped matching (or started over-matching) fails its own test instead of
reading green forever.
"""

import textwrap

from lib.git import git
from lib.invocation_sites import (
    claude_hook_files,
    claude_settings_entries,
    prek_hook_entries,
    systemd_exec_lines,
    workflow_run_steps,
)


def _write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body))


def _stage(repo):
    """`systemd_exec_lines` reads git's index, so the fixture tree becomes a checkout."""
    git("init", "-q", cwd=repo)
    git("add", ".", cwd=repo)


# --- prek.toml ---------------------------------------------------------------------------


def test_prek_hook_entries_finds_a_real_entry(tmp_path):
    _write(
        tmp_path / "prek.toml",
        """
        [[repos]]
        [[repos.hooks]]
        id = "validate-thing"
        entry = "uv run python scripts/validate/validate_thing.py"
        """,
    )
    found = dict(prek_hook_entries(tmp_path))
    assert found["prek.toml hook 'validate-thing' entry="] == (
        "uv run python scripts/validate/validate_thing.py"
    )


def test_prek_hook_entries_skips_a_hook_with_no_entry(tmp_path):
    _write(
        tmp_path / "prek.toml",
        """
        [[repos]]
        [[repos.hooks]]
        id = "trailing-whitespace"
        """,
    )
    assert prek_hook_entries(tmp_path) == []


# --- GitHub Actions workflows --------------------------------------------------------------


def test_workflow_run_steps_finds_a_run_field(tmp_path):
    _write(
        tmp_path / ".github" / "workflows" / "ci.yml",
        """
        jobs:
          test:
            steps:
              - run: uv run python scripts/dev/thing.py
        """,
    )
    out = workflow_run_steps(tmp_path)
    assert out == [
        (
            ".github/workflows/ci.yml job 'test' step 0",
            "uv run python scripts/dev/thing.py",
        )
    ]


def test_workflow_run_steps_skips_a_step_with_no_run_field(tmp_path):
    _write(
        tmp_path / ".github" / "workflows" / "ci.yml",
        """
        jobs:
          test:
            steps:
              - uses: actions/checkout@v4
        """,
    )
    assert workflow_run_steps(tmp_path) == []


# --- .claude/hooks wrappers ------------------------------------------------------------------


def test_claude_hook_files_finds_a_wrapper(tmp_path):
    _write(tmp_path / ".claude" / "hooks" / "block-thing.py", "print('hi')\n")
    found = claude_hook_files(tmp_path)
    assert [p.name for p in found] == ["block-thing.py"]


def test_claude_hook_files_skips_a_test_file(tmp_path):
    _write(tmp_path / ".claude" / "hooks" / "test_block_thing.py", "print('hi')\n")
    assert claude_hook_files(tmp_path) == []


# --- systemd units -----------------------------------------------------------------------


def test_systemd_exec_lines_finds_an_execstart_line(tmp_path):
    _write(
        tmp_path / "k8s" / "roles" / "r" / "templates" / "thing.service.j2",
        """
        [Unit]
        Description=Thing
        [Service]
        ExecStart=/opt/thing/run.py
        """,
    )
    _stage(tmp_path)
    out = systemd_exec_lines(tmp_path)
    assert len(out) == 1
    assert out[0][1].strip() == "ExecStart=/opt/thing/run.py"


def test_systemd_exec_lines_skips_a_non_execstart_line(tmp_path):
    _write(
        tmp_path / "k8s" / "roles" / "r" / "templates" / "thing.service.j2",
        """
        [Unit]
        Description=scripts/dev/thing.py is not an ExecStart line
        """,
    )
    _stage(tmp_path)
    assert systemd_exec_lines(tmp_path) == []


# --- .claude/settings*.json permissions -----------------------------------------------------


def test_claude_settings_entries_finds_an_allow_entry(tmp_path):
    _write(
        tmp_path / ".claude" / "settings.json",
        """
        {"permissions": {"allow": ["Bash(uv run python scripts/dev/thing.py:*)"]}}
        """,
    )
    out = claude_settings_entries(tmp_path)
    assert out == [
        (
            ".claude/settings.json permissions.allow",
            "Bash(uv run python scripts/dev/thing.py:*)",
        )
    ]


def test_claude_settings_entries_is_empty_with_no_permissions_block(tmp_path):
    _write(tmp_path / ".claude" / "settings.json", "{}")
    assert claude_settings_entries(tmp_path) == []

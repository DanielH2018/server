"""The `rumdl` prek hook reads every CLAUDE.md, fails on a lint error and allows a long line.

Each test runs the hook's own `entry` from the repo root, so [tool.rumdl] configures it, over
one scratch CLAUDE.md. rumdl is in the `lint` group, which CI's pytest shards skip, so the
`rumdl-red-proof` prek hook runs this module in the hooks job instead.

Run: uv run pytest tests/repo/ci_workflows/test_rumdl_hook.py
"""

import re
import shlex
import shutil
import subprocess
import tomllib

import pytest
from lib.repo_paths import REPO

needs_rumdl = pytest.mark.skipif(
    shutil.which("rumdl") is None,
    reason="rumdl is in the lint group; the rumdl-red-proof prek hook runs this",
)


def _hook() -> dict:
    config = tomllib.loads((REPO / "prek.toml").read_text())
    (hook,) = [
        hook
        for repo in config["repos"]
        for hook in repo.get("hooks", [])
        if hook.get("id") == "rumdl"
    ]
    return hook


def _hook_on(path) -> tuple[int, str]:
    done = subprocess.run(
        [*shlex.split(_hook()["entry"]), str(path)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return done.returncode, done.stdout + done.stderr


def test_the_hook_reads_every_claude_md_and_rules_file():
    scope = re.compile(_hook()["files"])
    for path in (
        "CLAUDE.md",
        "k8s/roles/authelia/CLAUDE.md",
        ".claude/rules/secrets.md",
    ):
        assert scope.search(path), path


@needs_rumdl
def test_a_heading_with_no_blank_line_below_is_flagged(tmp_path):
    path = tmp_path / "CLAUDE.md"
    path.write_text("# Role\n\n## Traps\nA line right under the heading.\n")
    rc, out = _hook_on(path)
    assert rc == 1, out
    assert "MD022" in out, out


@needs_rumdl
def test_a_line_past_any_wrap_width_is_clean(tmp_path):
    path = tmp_path / "CLAUDE.md"
    path.write_text("# Role\n\n" + " ".join(["word"] * 60) + "\n")
    rc, out = _hook_on(path)
    assert rc == 0, out

#!/usr/bin/env python3
"""The agent user takes the operator's dotfiles through chezmoi, and only their agent variant.

claude-dotfiles-sync.sh pulls the agent's chezmoi source and applies it as the agent. Two
properties carry the safety. A source that does not render the dotfiles' `is-agent` template
as true would hand the agent the operator's .gitconfig, so the script refuses to apply it. And
a plain apply sets every directory to the source's mode: ~/.claude to 0700, which cuts the
operator off from the agent's memory store and artifacts, and ~/.config/gh, which holds the
agent's GitHub token, to 0755. So the script applies every directory but those two first and
everything else without directories second. The script runs here against real scratch repositories and a
chezmoi stand-in that records each call.

Run: uv run pytest hosts/tests/claude_code/test_agent_dotfiles.py
"""

import json
import re
import subprocess
from pathlib import Path

import pytest
from _host_packages import package, shipped_text
from _setup_render import CLAUDE_CODE
from lib.git_testing import commit, git, init_repo, scrubbed_env
from lib.proc_testing import run, write_exec

ROLE = CLAUDE_CODE
SCRIPT = ROLE / "files" / "claude-dotfiles-sync.sh"

# `managed` lists ~/.claude and ~/.config/gh, whose modes the role sets and the first pass must
# leave out.
CHEZMOI_STUB = """\
log="$STUB_CALLS"
case "$1" in
  source-path) echo "$STUB_SOURCE/home" ;;
  init) echo "init agent=$(grep -c 'agent = true' "$HOME/.config/chezmoi/chezmoi.toml")" >> "$log" ;;
  execute-template) printf '%s' "$STUB_IS_AGENT" ;;
  managed) printf '%s\\n' "$HOME/.claude" "$HOME/.claude/skills" "$HOME/.config" "$HOME/.config/gh" "$HOME/.config/nvim" ;;
  apply) echo "$*" >> "$log" ;;
  *) echo "unexpected: $*" >> "$log"; exit 2 ;;
esac
"""


class Agent:
    """A dotfiles origin, the agent's chezmoi source cloned from it, and the agent's home."""

    def __init__(self, root: Path) -> None:
        self.origin = init_repo(root / "origin.git", bare=True)
        self.pusher = init_repo(root / "pusher")
        commit(self.pusher, "seed", **{"home/dot_bashrc": "1\n"})
        git(self.pusher, "remote", "add", "origin", str(self.origin))
        git(self.pusher, "push", "-q", "origin", "master")
        self.source = root / "source"
        git(root, "clone", "-q", str(self.origin), str(self.source))
        self.home = root / "home"
        (self.home / ".config" / "chezmoi").mkdir(parents=True)
        self.config = self.home / ".config" / "chezmoi" / "chezmoi.toml"
        self.config.write_text("[data]\n    work = false\n")
        self.seed = self.home / ".config" / "chezmoi" / "seed.toml"
        self.seed.write_text("[data]\n    work = false\n    agent = true\n")
        self.chezmoi = root / "chezmoi"
        write_exec(self.chezmoi, CHEZMOI_STUB)
        self.calls = root / "calls.log"

    def push(self) -> None:
        commit(self.pusher, "upstream", **{"home/dot_bashrc": "2\n"})
        git(self.pusher, "push", "-q", "origin", "master")

    def sync(self, is_agent: str = "true") -> subprocess.CompletedProcess[str]:
        return run(
            ["bash", str(SCRIPT), str(self.chezmoi), str(self.seed)],
            env=scrubbed_env(
                HOME=str(self.home),
                USER="claude",
                STUB_CALLS=str(self.calls),
                STUB_SOURCE=str(self.source),
                STUB_IS_AGENT=is_agent,
            ),
        )

    def log(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []


@pytest.fixture
def agent(tmp_path: Path) -> Agent:
    return Agent(tmp_path)


def test_the_agent_variant_is_applied_in_two_passes_that_spare_the_role_owned_dirs(
    agent: Agent,
) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-clone-sync`, `claude-dotfiles-sync`)
    result = agent.sync()
    assert result.returncode == 0, result.stderr
    home = agent.home
    assert agent.log() == [
        "init agent=1",
        # Non-recursive, or applying ~/.config reaches ~/.config/gh beneath it.
        f"apply --force --no-tty --include=dirs --recursive=false {home}/.claude/skills "
        f"{home}/.config {home}/.config/nvim",
        "apply --force --no-tty --exclude=dirs",
    ]
    assert result.stdout.startswith("applied at ")


def test_a_source_without_the_agent_variant_is_refused(agent: Agent) -> None:
    """Applied anyway, it would write the operator's .gitconfig over the agent's identity."""
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-clone-sync`, `claude-dotfiles-sync`)
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-clone-sync`, `claude-dotfiles-sync`)
    result = agent.sync(is_agent="")
    assert result.returncode == 1
    assert "does not render the agent variant" in result.stderr
    assert not any(line.startswith("apply") for line in agent.log())


def test_a_moved_source_reports_the_range(agent: Agent) -> None:
    agent.push()
    result = agent.sync()
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("applied ") and ".." in result.stdout


DOTFILES_UNIT = "/usr/lib/systemd/system/homelab-claude-dotfiles-sync.service"


def declared_agent_uid(host: str) -> int:
    manifest = json.loads(package(host).files["/usr/lib/homelab/manifest.json"][0])
    return {u["name"]: u["uid"] for u in manifest["users"]["users"]}["claude"]


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_the_unit_points_at_the_runtime_dir_of_the_uid_the_package_declares_is_clean(
    host: str,
) -> None:
    unit = shipped_text(host, DOTFILES_UNIT)
    lines = re.findall(r"^Environment=XDG_RUNTIME_DIR=(.*)$", unit, re.M)
    assert lines == [f"/run/user/{declared_agent_uid(host)}"]

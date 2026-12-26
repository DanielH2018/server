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
from _agent_package import agent_setup_script
from _host_packages import package, shipped_text
from _setup_render import CLAUDE_CODE, render_component_text
from lib.estate import Estate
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


def test_every_run_renders_from_the_seed_so_the_agent_answer_survives(
    agent: Agent,
) -> None:
    """A render from a template that predates the prompt drops `agent` from chezmoi.toml."""
    agent.sync()
    assert agent.log()[0] == "init agent=1"
    assert agent.config.read_text() == agent.seed.read_text()


def test_a_moved_source_reports_the_range(agent: Agent) -> None:
    agent.push()
    result = agent.sync()
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("applied ") and ".." in result.stdout


def test_the_unit_runs_the_script_as_the_agent_with_its_seed() -> None:
    unit = render_component_text(
        "claude-code",
        "claude-dotfiles-sync.service.j2",
        {"claude_code_agent_dotfiles": True},
    )
    assert "User=claude\n" in unit
    assert (
        "ExecStart=/usr/local/bin/claude-dotfiles-sync.sh /var/lib/claude/.local/bin/chezmoi "
        "/var/lib/claude/.config/chezmoi/seed.toml\n"
    ) in unit
    assert "OnFailure=homelab-alert@%n.service\n" in unit


DOTFILES_UNIT = "/usr/lib/systemd/system/homelab-claude-dotfiles-sync.service"


def runtime_dir_problem(unit: str, uid: int) -> str | None:
    """Why `unit` gives `systemctl --user` no runtime directory of `uid`, or None."""
    lines = re.findall(r"^Environment=XDG_RUNTIME_DIR=(.*)$", unit, re.M)
    if lines != [f"/run/user/{uid}"]:
        return f"XDG_RUNTIME_DIR lines {lines}, want /run/user/{uid}"
    return None


def declared_agent_uid(host: str) -> int:
    manifest = json.loads(package(host).files["/usr/lib/homelab/manifest.json"][0])
    return {u["name"]: u["uid"] for u in manifest["users"]["users"]}["claude"]


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_the_unit_points_at_the_runtime_dir_of_the_uid_the_package_declares_is_clean(
    host: str,
) -> None:
    unit = shipped_text(host, DOTFILES_UNIT)
    assert runtime_dir_problem(unit, declared_agent_uid(host)) is None


@pytest.mark.parametrize(
    "line",
    ["Environment=XDG_RUNTIME_DIR=/run/user/%U\n", ""],
    ids=["specifier", "missing"],
)
def test_a_unit_without_the_agents_runtime_dir_is_flagged(line: str) -> None:
    unit = re.sub(
        r"^Environment=XDG_RUNTIME_DIR=.*\n",
        line,
        shipped_text("daniel-server", DOTFILES_UNIT),
        flags=re.M,
    )
    assert runtime_dir_problem(unit, declared_agent_uid("daniel-server")) is not None


def test_the_seed_answers_agent_true() -> None:
    seed = render_component_text("claude-code", "agent-chezmoi-seed.toml.j2", {})
    assert "    agent = true\n" in seed
    assert '    profile = "server"\n' in seed


@pytest.mark.parametrize(
    ("operator_read", "modes"), [(True, ("0710", "0640")), (False, ("0700", "0600"))]
)
def test_the_operator_reads_the_seed_only_under_operator_read(
    operator_read: bool, modes: tuple[str, str], tmp_path: Path
) -> None:
    """The operator reads seed.toml directly, since rootq refuses any path under the
    agent-owned home. The False case holds the flag-off modes, so an expression
    that always opens the seed fails it."""
    setup = agent_setup_script(tmp_path, claude_code_agent_operator_read=operator_read)
    dir_mode, seed_mode = modes
    assert f'dir {dir_mode} "$home/.config/chezmoi"' in setup
    assert f"put {seed_mode} chezmoi-seed.toml .config/chezmoi/seed.toml" in setup


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_every_agent_host_switches_the_dotfiles_on(host: str) -> None:
    """Each host with the agent user gives it the dotfiles, whose settings and claude-guard
    hook bound every headless batch."""
    merged = Estate().role_vars(ROLE, host)
    assert merged["claude_code_agent_user_enabled"] is True
    assert merged["claude_code_agent_dotfiles"] is True

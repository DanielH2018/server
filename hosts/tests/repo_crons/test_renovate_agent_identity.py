#!/usr/bin/env python3
"""The unattended session runs as its own user and holds nothing that can reach master.

The session reads third-party text: release notes, changelogs and PR bodies. So the unit runs
it as `renovate-agent` with a GitHub token that can neither push nor merge, and the one
privileged thing it can do is write a request that the controller, `renovate-agent-ctl`, may
act on. The lander re-checks the PR and lands it as the operator. Each test pins one leg of
that. A leg that slips fails no deploy: the unit still starts, only with more reach than the
design gives it.

Run: uv run pytest hosts/tests/repo_crons/test_renovate_agent_identity.py
"""

import json
import re
import shlex
from pathlib import Path

import claude_config_render
import pytest
import land_dotfiles_pr
import run_requests
from _helpers import REPO
from _setup_render import COMPONENTS, render_component_text
from _unit_text import directive
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import run
from renovate_repos import LANDERS, PRRef

NAME = "renovate-agent"
COMPONENT = COMPONENTS / NAME
SPEC: dict = as_object(
    yaml_fast.safe_load((COMPONENT / "component.yml").read_text()),
    "renovate-agent component.yml",
)
UNIT = "homelab-renovate-agent.service.j2"
LANDER = "renovate-agent-land@.service.j2"
DOTFILES_LANDER = "homelab-renovate-agent-land-dotfiles@.service.j2"
PROMPT = "prompt.txt.j2"
CONFIG_ENV = "config.env.j2"
SESSION_UNIT = "homelab-renovate-agent-session.service.j2"
SESSION_CONF = "session.conf.j2"
# The pinned users (templates/renovate-agent-pins.j2), which no inventory value moves.
SESSION_USER = "renovate-agent"
CTL_USER = "renovate-agent-ctl"
HOOKS = REPO / ".claude" / "hooks"

GH = "renovate_agent_gh_token"
GH_READ = "renovate_agent_gh_read_token"
CLAUDE = "renovate_agent_claude_oauth_token"
# Values no secret, path or login holds, so a render carrying one carries THAT variable.
HOME = "/srv/identity-sentinel-home"
CLONE = "/srv/identity-sentinel-clone"
# The controller's toolchain and clone, pinned in templates/renovate-agent-pins.j2.
TOOLS_DIR = "/var/lib/renovate-agent-tools"
CLONE_DIR = "/var/lib/renovate-agent-clone"
USER = "identity-sentinel-user"
OPERATOR = "identity-sentinel-operator"
GH_SENTINEL = "identity-sentinel-gh-token"
GH_READ_SENTINEL = "identity-sentinel-gh-read-token"
WEBHOOK_SENTINEL = "identity-sentinel-webhook"
CLAUDE_SENTINEL = "identity-sentinel-claude-token"
MOVED = {
    "renovate_agent_home": HOME,
    "renovate_agent_clone_dir": CLONE,
    "renovate_agent_user": USER,
    "sys_user": OPERATOR,
    GH: GH_SENTINEL,
    GH_READ: GH_READ_SENTINEL,
    CLAUDE: CLAUDE_SENTINEL,
    "discord_alert_webhook": WEBHOOK_SENTINEL,
    "renovate_agent_ctl_home": "/srv/identity-sentinel-ctl",
}
SETTINGS = "/var/lib/homelab-claude-config/current/renovate.json"
# Any PR number the lander accepts, standing in for the prompt's `<n>`.
PR = "3337"


class _Starts:
    """Records each process the runner starts and answers it as a lander that settled."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv, cwd=None, timeout=120, stdin_text=None):
        self.calls.append(argv)
        return 0, "success\n"


def render(template: str, overrides: dict | None = None) -> str:
    return render_component_text(NAME, template, overrides)


def output(path: str) -> dict:
    found = [o for o in SPEC["outputs"] if o["path"] == path]
    assert len(found) == 1, f"expected one output at {path!r}, found {len(found)}"
    return found[0]


def test_the_session_runs_as_its_own_user_in_its_own_clone() -> None:
    """The user, the clone and the toolchain are pinned, so no inventory value moves them."""
    unit = render(SESSION_UNIT, MOVED)
    assert directive(unit, "User") == [SESSION_USER]
    assert directive(unit, "WorkingDirectory") == [CLONE_DIR]
    envs = directive(unit, "Environment")
    assert f"HOME={HOME}" in envs
    assert any(e.startswith(f"PATH={TOOLS_DIR}/.local/bin:") for e in envs)
    assert f"GIT_CONFIG_VALUE_0={CLONE_DIR}" in envs
    config = render(SESSION_CONF, MOVED)
    assert f"\nREPO_DIR={CLONE_DIR}\n" in config, (
        "the session must work in the controller's clone, never the primary checkout"
    )
    assert f"\nCLAUDE_BIN={TOOLS_DIR}/.local/bin/claude\n" in config
    assert CLONE not in unit + config
    # Without the package block-footguns asks on every `gh` command, and an unattended `ask` is a
    # denial.
    guard = re.search(
        r'"CLAUDE_GUARD_HOME", "~(/[^"]+)"', (HOOKS / "_claude_guard.py").read_text()
    )
    assert guard, "the hook no longer names its claude_guard directory"
    assert f"CLAUDE_GUARD_HOME={TOOLS_DIR}{guard.group(1)}" in envs
    assert f"\nSETTINGS_FILE={SETTINGS}\n" in config


def test_the_runner_runs_as_the_controller_with_its_own_lock() -> None:
    """The controller runs the runner; the session's group lets it read
    what the session writes into the exchange."""
    unit = render(UNIT, MOVED)
    assert directive(unit, "User") == [CTL_USER]
    assert directive(unit, "SupplementaryGroups") == [SESSION_USER]
    assert directive(unit, "ExecStart")[0].startswith(
        "/usr/bin/flock -n /var/lib/renovate-agent-ctl/run.lock"
    ), (
        "fs.protected_regular=2 refuses an O_CREAT open of another user's lock in /run/lock"
    )
    assert not any(
        HOME in v for v in directive(unit, "ExecStart") + directive(unit, "Environment")
    ), "the controller must run nothing from the session user's home"


# The directives that decide what the session's processes run and read.
_REACHING = ("User", "WorkingDirectory", "Environment", "EnvironmentFile", "ExecStart")


def operator_reach(unit_text: str, operator: str) -> list[str]:
    """Every directive value naming the operator's user or home. Empty means none does.

    `/usr/local/bin/uv` counts: it is a copy of the operator's uv install. The agent runs its own
    copy and Python under its own home.
    """
    return [
        f"{key}={value}"
        for key in _REACHING
        for value in directive(unit_text, key)
        if value == operator or "/home/" in value or "/usr/local/bin/uv" in value
    ]


@pytest.mark.parametrize("template", [UNIT, SESSION_UNIT])
def test_the_session_unit_reaches_nothing_of_the_operators(template) -> None:
    assert operator_reach(render(template, {"sys_user": OPERATOR}), OPERATOR) == []


def test_a_unit_running_from_the_operators_home_is_flagged() -> None:
    unit = "User=op\nEnvironment=PATH=/home/op/.local/bin\nExecStart=/usr/local/bin/uv run x\n"
    assert operator_reach(unit, "op") == [
        "User=op",
        "Environment=PATH=/home/op/.local/bin",
        "ExecStart=/usr/local/bin/uv run x",
    ]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("NoNewPrivileges", "yes"),
        ("ProtectHome", "yes"),
        ("ProtectProc", "invisible"),
    ],
)
@pytest.mark.parametrize("template", [UNIT, SESSION_UNIT])
def test_the_unit_hides_what_another_local_user_could_still_read(
    key: str, value: str, template: str
) -> None:
    assert directive(render(template), key) == [value]


def test_the_session_holds_only_the_read_token_and_the_controller_the_write_one() -> (
    None
):
    """The write token never reaches the session's environment."""
    # fact: .claude/skills/renovate-prs/SKILL.md#4. Finish the incomplete ones in a worktree
    session = render("session.env.j2", MOVED)
    assert f"\nGH_TOKEN={GH_READ_SENTINEL}\n" in session
    assert f"\nCLAUDE_CODE_OAUTH_TOKEN={CLAUDE_SENTINEL}\n" in session
    assert GH_SENTINEL + "\n" not in session
    ctl = render("ctl.env.j2", MOVED)
    assert f"\nGH_TOKEN={GH_SENTINEL}\n" in ctl
    assert GH_READ_SENTINEL not in ctl and CLAUDE_SENTINEL not in ctl
    landers = (LANDER, DOTFILES_LANDER)
    for template in (UNIT, SESSION_UNIT, *landers, CONFIG_ENV, SESSION_CONF, PROMPT):
        text = render(template, MOVED)
        assert not any(
            s in text for s in (GH_SENTINEL, GH_READ_SENTINEL, CLAUDE_SENTINEL)
        ), f"{template} carries a token"
    assert directive(render(SESSION_UNIT), "EnvironmentFile") == [
        "/etc/renovate-agent/session.env"
    ]
    assert directive(render(UNIT), "EnvironmentFile") == ["/etc/renovate-agent/ctl.env"]
    for template in (UNIT, SESSION_UNIT, *landers):
        # `systemctl show` serves a unit's content to any local user.
        assert WEBHOOK_SENTINEL not in render(template, MOVED), template
    for path, keys in (
        ("/etc/renovate-agent/session.env", [GH_READ, CLAUDE]),
        ("/etc/renovate-agent/ctl.env", [GH]),
    ):
        written = output(path)
        assert (written["owner"], written["group"], written["mode"]) == (
            "root",
            "root",
            "0600",
        )
        assert sorted(written["keys"]) == sorted(keys)


def test_the_session_cannot_rewrite_its_own_config() -> None:
    """A steered session could raise its budget or swap PROMPT_FILE for the next run."""
    config = output("/etc/renovate-agent/config.env")
    assert (config["owner"], config["group"], config["mode"]) == (
        "root",
        CTL_USER,
        "0640",
    )
    # The session reads only its own config, which carries no webhook.
    assert WEBHOOK_SENTINEL not in render(SESSION_CONF, MOVED)
    assert WEBHOOK_SENTINEL in render(CONFIG_ENV, MOVED)


def _seconds(span: str) -> int:
    minutes = re.fullmatch(r"(\d+)min", span)
    assert minutes, f"expected a span in minutes, got {span!r}"
    return int(minutes.group(1)) * 60


def _config(key: str) -> int:
    return int(render(CONFIG_ENV).split(f"\n{key}=")[1].split("\n")[0])


def test_the_runs_deadline_holds_the_session_and_one_whole_landing() -> None:
    """The runner lands after the session, inside RUN_TIMEOUT_S."""
    landing_s = _seconds(directive(render(LANDER), "TimeoutStartSec")[-1])
    assert _config("SESSION_TIMEOUT_S") + landing_s <= _config("RUN_TIMEOUT_S")


@pytest.mark.parametrize(
    "repo, script",
    [("server", "land_renovate_pr.py"), ("dotfiles", "land_dotfiles_pr.py")],
)
def test_the_runner_lands_through_the_lander_the_polkit_rule_admits(
    repo: str, script: str
) -> None:
    """The runner starts the unit the rule admits and reads the file the lander writes."""
    # fact: hosts/components/renovate-agent/CLAUDE.md#Autonomous-role contract (it merges and deploys with no human in the loop)
    # fact: .claude/skills/renovate-prs/SKILL.md#6. Land them one at a time
    gh = _Starts()
    run_requests._land(PRRef(repo, int(PR)), run_requests.AgentTools(run=gh), 60)
    lander = LANDERS[repo]
    unit = f"{lander.template}@{PR}.service"
    assert ["systemctl", "start", unit] in gh.calls
    rule = render("50-renovate-agent-land.rules.j2")
    pattern = re.search(r"if \(!/(.+?)/\.test\(action\.lookup\(\"unit\"\)\)\)", rule)
    assert pattern and re.fullmatch(pattern.group(1).strip("^$"), unit)
    text = render(f"{lander.template}@.service.j2")
    assert directive(text, "ExecStart")[0].endswith(f"/{script} %i")
    assert directive(text, "SuccessExitStatus") == ["3"]
    [state] = directive(text, "StateDirectory")
    assert f"/var/lib/{state}" == lander.verdict_dir
    assert f"{lander.verdict_dir}/%i.verdict" in directive(text, "ExecStartPre")[0]


OVERLAY = COMPONENT / "files/claude-settings-overlay.json"
TRIAGE_OVERLAY = COMPONENTS / "claude-code/files/claude-triage-settings-overlay.json"
# The dotfiles render's two permission planes, with the operator's own clearances in each.
AUTO_MODE = {
    "hard_deny": ["a push to `master`"],
    "soft_deny": ["a deploy"],
    "environment": ["a homelab"],
    "classifyAllShell": True,
}
DOTFILES_RENDER = {
    "permissions": {"deny": ["Bash(kubectl delete:*)"], "allow": ["Bash(land.sh:*)"]},
    "autoMode": {**AUTO_MODE, "allow": ["the operator's own sessions may land"]},
}


def session_settings(overlay: Path = OVERLAY) -> dict:
    """What homelab-claude-config-render publishes for the session from DOTFILES_RENDER."""
    base = claude_config_render.floor(DOTFILES_RENDER)
    return claude_config_render.merge(base, json.loads(overlay.read_text()))


def hook_commands(settings: dict, event: str, matcher: str) -> list[str]:
    return [
        hook["command"]
        for entry in settings.get("hooks", {}).get(event, [])
        if entry.get("matcher") == matcher
        for hook in entry["hooks"]
    ]


def test_the_session_settings_run_the_shared_guard_hooks() -> None:
    """claude-guard on every Bash call, and the secret-file deny on every file tool, from the
    controller's copy of the hooks, which the session cannot edit."""
    settings = session_settings()
    hooks = f"{TOOLS_DIR}/.claude/hooks"
    assert hook_commands(settings, "PreToolUse", "Bash") == [
        f"{hooks}/guard-pre-tool-use.sh"
    ]
    assert hook_commands(settings, "PermissionRequest", "Bash") == [
        f"{hooks}/guard-permission-request.sh"
    ]
    assert hook_commands(settings, "PreToolUse", "Read|Edit|Write|NotebookEdit") == [
        f"{hooks}/protect-secrets.sh"
    ]


def test_the_shipped_overlay_denies_sudo_and_edits_of_what_guards_the_session() -> None:
    """Read from the overlay, because the dotfiles render may carry the same rules today."""
    assert {
        "Bash(sudo:*)",
        "Edit(~/.claude/settings.json)",
        "Edit(~/.claude/hooks/**)",
        "Edit(~/.local/share/claude-guard/**)",
    } <= set(json.loads(OVERLAY.read_text())["permissions"]["deny"])


@pytest.mark.parametrize(
    "overlay", [OVERLAY, TRIAGE_OVERLAY], ids=["renovate", "triage"]
)
def test_the_auto_mode_floor_reaches_each_session_without_the_operators_clearances(
    overlay: Path,
) -> None:
    """The wrapper runs the session in auto mode, where the classifier reads these rules."""
    assert session_settings(overlay)["autoMode"] == AUTO_MODE


def test_the_session_settings_lock_out_bypass_mode() -> None:
    permissions = session_settings()["permissions"]
    assert permissions["disableBypassPermissionsMode"] == "disable"
    assert "allow" not in permissions, (
        "the floor ships denies only; the wrapper's permission mode decides the rest"
    )


def test_land_sh_ends_its_landing_before_the_lander_script_kills_it() -> None:
    """land_renovate_pr.py's LAND_TIMEOUT_S counts from land.sh's start, as LAND_DEADLINE does.

    The reboot window can add LAND_WINDOW_GRACE to the promotion wait, so the script's
    kill covers both.
    """
    script = (COMPONENT / "files" / "land_renovate_pr.py").read_text()
    (timeout,) = re.findall(r"^LAND_TIMEOUT_S = (\d+)$", script, re.MULTILINE)
    deadlines = [
        e.split("=", 1)[1]
        for e in directive(render(LANDER), "Environment")
        if e.startswith("LAND_DEADLINE=")
    ]
    graces = [
        e.split("=", 1)[1]
        for e in directive(render(LANDER), "Environment")
        if e.startswith("LAND_WINDOW_GRACE=")
    ]
    assert deadlines and graces
    assert 0 < int(deadlines[-1]) + int(graces[-1]) <= int(timeout)


SCRIPT_OVERHEAD_S = 60


def test_the_lock_wait_and_the_landing_both_fit_inside_the_units_timeout() -> None:
    """systemd counts the flock wait against TimeoutStartSec; LAND_DEADLINE does not."""
    unit = render(LANDER)
    timeout = _seconds(directive(unit, "TimeoutStartSec")[-1])
    (flock_wait,) = re.findall(r"flock -w (\d+) ", directive(unit, "ExecStart")[0])
    (deadline,) = [
        e.split("=", 1)[1]
        for e in directive(unit, "Environment")
        if e.startswith("LAND_DEADLINE=")
    ]
    script = (COMPONENT / "files" / "land_renovate_pr.py").read_text()
    (land_timeout,) = re.findall(r"^LAND_TIMEOUT_S = (\d+)$", script, re.MULTILINE)
    landing = max(int(deadline), int(land_timeout))
    assert int(flock_wait) + landing + SCRIPT_OVERHEAD_S <= timeout


def test_the_dotfiles_landers_unit_sets_every_name_its_script_reads() -> None:
    """The script has a default for each, so a misspelt name would go unnoticed."""
    script = (COMPONENT / "files" / "land_dotfiles_pr.py").read_text()
    read = set(re.findall(r'"(RENOVATE_AGENT_\w+)"', script))
    envs = directive(render(DOTFILES_LANDER, MOVED), "Environment")
    unit = dict(e.split("=", 1) for e in envs)
    assert read == {name for name in unit if name.startswith("RENOVATE_AGENT_")}
    checkout = f"/home/{OPERATOR}/.local/share/chezmoi"
    assert unit["RENOVATE_AGENT_DOTFILES_DIR"] == checkout
    assert directive(render(DOTFILES_LANDER, MOVED), "User") == [OPERATOR]


def test_the_dotfiles_landers_waits_fit_inside_its_units_timeout() -> None:
    """A lander systemd stops leaves no verdict, and may have merged."""
    timeout = _seconds(directive(render(DOTFILES_LANDER), "TimeoutStartSec")[-1])
    waits = land_dotfiles_pr.LOCK_WAIT_S + land_dotfiles_pr.SYNC_TIMEOUT_S
    # Ten reads of GitHub, each at its two-minute limit.
    assert waits + 10 * 120 <= timeout


def test_a_lock_wait_that_times_out_leaves_no_earlier_verdict(tmp_path) -> None:
    """The verdict file is overwritten before the flock wait, not only once the script runs."""
    unit = render(LANDER)
    script = (COMPONENT / "files" / "land_renovate_pr.py").read_text()
    (results_dir,) = re.findall(r'^RESULTS_DIR = "([^"]+)"$', script, re.MULTILINE)
    (pre,) = directive(unit, "ExecStartPre")
    stale = tmp_path / f"{PR}.verdict"
    stale.write_text("VERDICT: settled\n")
    command = shlex.split(pre.replace("%i", PR).replace(results_dir, str(tmp_path)))
    run(command, check=True)
    assert stale.read_text().startswith("VERDICT: none")

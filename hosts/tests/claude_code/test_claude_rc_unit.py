#!/usr/bin/env python3
"""The claude-rc systemd unit must carry the flags and env that keep it from failing silently.

claude-rc.service supervises `claude rc`, the Remote Control host that lets sessions be
created from a phone. Two of its lines exist purely to defeat failures that produce no error:

1. `--spawn=` must be passed explicitly. With it omitted, Claude Code builds a readline
   interface on stdin to ask which spawn mode to use (guarded on `process.stdin.isTTY`).
   Under systemd there is no stdin to answer it, so the host sits there having never
   connected — a hang, not a crash, so `Restart=always` never fires and the unit reads
   `active` the whole time.

2. `PATH` must name `/usr/local/bin`. systemd supplies a minimal PATH exactly as cron does,
   and this is the same trap already recorded for the host crons: without it a spawned
   session loses kubectl and uv, then reports an EMPTY CLUSTER rather than failing.

Both are invisible at deploy time — Ansible reports the template as applied either way — and
both surface only as a session that hangs or quietly sees nothing. That is the class this
repo escalates from a comment into a check.

`MemoryMax=` is asserted absent because the fleet's one hard limit is on `user.slice`, and
`OOMPolicy=continue` is asserted so that a kill of one process there does not end this unit.

The unit's `PYTEST_XDIST_AUTO_NUM_WORKERS`, `MemoryHigh`, `MemorySwapMax` and `Slice=` lines
render from role variables. `CAPS` in `test_claude_login_slice_caps.py` holds each one to its
variable, beside the same caps on the login sessions.

Run: uv run pytest hosts/tests/claude_code/test_claude_rc_unit.py
"""

import re

import pytest
from _setup_render import CLAUDE_CODE, render_component_text, role_context
from _unit_text import directive

COMPONENT = "claude-code"
ROLE_DIR = CLAUDE_CODE
TEMPLATES = ROLE_DIR / "templates"
DEFAULTS = ROLE_DIR / "defaults" / "main.yml"
UNIT = "claude-rc.service.j2"


@pytest.fixture(scope="module")
def unit() -> str:
    assert (TEMPLATES / UNIT).is_file(), (
        f"{UNIT} is missing — the Remote Control host unit is gone"
    )
    return render(UNIT)


def test_execstart_passes_the_spawn_and_permission_modes_explicitly(unit: str) -> None:
    """Omitting --spawn makes the host prompt on a stdin systemd does not give it."""
    exec_starts = directive(unit, "ExecStart")
    assert len(exec_starts) == 1, f"expected exactly one ExecStart, got {exec_starts}"
    assert "--spawn=" in exec_starts[0], (
        "ExecStart must pass --spawn= explicitly. Without it the host reads a spawn-mode "
        "answer from stdin and hangs under systemd, while the unit still reads active."
    )
    assert "--permission-mode" in exec_starts[0], (
        "a session reachable from a phone must not inherit a default that can change"
    )


def test_path_includes_usr_local_bin(unit: str) -> None:
    """Without /usr/local/bin a spawned session reports an empty cluster instead of failing."""
    paths = [v for v in directive(unit, "Environment") if v.startswith("PATH=")]
    assert paths, (
        "the unit must set Environment=PATH= — systemd's default omits /usr/local/bin"
    )
    # systemd's last assignment of a variable wins, so the effective PATH is paths[-1].
    assert "/usr/local/bin" in paths[-1], (
        f"PATH must include /usr/local/bin (kubectl, uv); got {paths[-1]}"
    )


def test_a_kill_of_one_process_does_not_end_the_unit(unit: str) -> None:
    """systemd's default, `stop`, ends every phone session when the kernel kills one process."""
    assert directive(unit, "OOMPolicy") == ["continue"]


REAP_ENV = "CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP"
REAP_VAR = "claude_code_rc_disable_bg_shell_pressure_reap"


def render(template: str, **overrides: object) -> str:
    """One of this role's templates rendered at inventory values, `overrides` on top.

    Every assertion here goes through this rather than the template's text: raw text cannot
    tell an armed `{% if %}` toggle from a dead one, and it matches `{{ ... }}` for any value
    that has moved into a role default.
    """
    return render_component_text(COMPONENT, template, overrides)


def test_bg_shell_pressure_reap_is_disabled_by_default(unit: str) -> None:
    """A reaped background task is not a failed one, and it kills a landing mid-flight.

    Claude Code kills every running backgrounded Bash task on a Node `memoryPressure` event.
    The `land-after-merge` skill runs `land.sh --arm-merge` that way, so a reap between the
    arm and the CI wait merges the PR and deploys nothing.
    """
    assert re.search(rf"^{REAP_VAR}: *true\b", DEFAULTS.read_text(), re.M), (
        f"{REAP_VAR} must default to true in the role defaults, or an unattended landing "
        "can be killed after its auto-merge is armed and never followed through"
    )
    assert f"Environment={REAP_ENV}=1" in unit, (
        f"the unit must set Environment={REAP_ENV}=1 when {REAP_VAR} is true"
    )


HARDENING = ("ProtectHome", "BindPaths", "NoNewPrivileges", "PrivateTmp")
AGENT_UID = 996


def test_default_user_is_the_operator_and_the_unit_is_not_hardened(unit: str) -> None:
    """As the operator the hardening lines would hide the unit's own home and break sudo.

    `ProtectHome=` hides /home, where the operator's home is, and `NoNewPrivileges=yes`
    blocks the sudo a phone session uses. The lines belong to a non-operator user only,
    so the default render carries none of them.
    """
    sys_user = role_context(ROLE_DIR, {})["sys_user"]
    assert directive(unit, "User") == [sys_user]
    assert directive(unit, "Group") == [sys_user]
    for key in HARDENING:
        assert not directive(unit, key), (
            f"{key}= rendered for the operator; it must appear only when "
            "claude_code_user differs from sys_user"
        )
    assert not directive(unit, "UMask"), (
        "UMask= rendered for the operator; the operator's sessions keep systemd's default"
    )
    # Wants= would start the operator's user manager at boot on a host with no linger.
    ordering = directive(unit, "Wants") + directive(unit, "After")
    assert [v for v in ordering if v.startswith("user@")] == []


def test_agent_user_runs_from_its_own_home_with_hardening() -> None:
    """The rejecting half of the pair above: setting the var must move the unit and harden it."""
    ctx = role_context(ROLE_DIR, {"claude_code_user": "claude"})
    home = ctx["claude_code_agent_user_home"]
    moved = render(
        UNIT,
        claude_code_user=ctx["claude_code_agent_user"],
        claude_code_user_uid=AGENT_UID,
    )
    assert directive(moved, "User") == ["claude"]
    assert directive(moved, "Group") == ["claude"]
    assert directive(moved, "WorkingDirectory") == [f"{home}/server"]
    env = directive(moved, "Environment")
    assert f"HOME={home}" in env
    assert f"KUBECONFIG={home}/.kube/config" in env
    assert [v for v in env if v.startswith("PATH=")][-1].startswith(
        f"PATH={home}/.local/bin:"
    )
    assert f" {home}/.local/bin/claude rc " in directive(moved, "ExecStart")[0]
    for key in ("NoNewPrivileges", "PrivateTmp"):
        assert directive(moved, key) == ["yes"], (
            f"{key}=yes must render for the agent user"
        )
    assert directive(moved, "UMask") == ["0027"], (
        "the agent's unit must pin UMask=0027: group read on what a session creates, "
        "none for other"
    )
    # `yes` hides /run/user along with /home, and with it the bus `systemd-run --user` needs.
    assert directive(moved, "ProtectHome") == ["tmpfs"]
    assert directive(moved, "BindPaths") == [f"/run/user/{AGENT_UID}"]
    assert f"XDG_RUNTIME_DIR=/run/user/{AGENT_UID}" in env
    assert f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{AGENT_UID}/bus" in env
    # A missing bind source fails the unit's start, so the manager comes first.
    for key in ("After", "Wants"):
        assert f"user@{AGENT_UID}.service" in directive(moved, key)

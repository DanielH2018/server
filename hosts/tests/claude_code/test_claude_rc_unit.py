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

`MemoryMax=` is asserted absent for a different reason: systemd applies a memory cap to the
whole cgroup, so one runaway session would take the OOM kill for the host and every other
session with it.

3. `PYTEST_XDIST_AUTO_NUM_WORKERS` must be exported, and both it and `MemoryHigh` must render
   from variables rather than hardcoded numbers. This is the same silent class: nine
   concurrent `-n auto` pytest runs resolve to ~144 workers, fill the cgroup and take all 8 GB
   of the system's swap, and the host stalls unreachable while the
   unit read `active (running)`. A cap hardcoded in the template would pass a presence check
   while ignoring the default it is supposed to read, so each is tested as a pair: one render
   it must accept, one override it must follow.

Run: uv run pytest hosts/tests/claude_code/test_claude_rc_unit.py
"""

import json
import re

import pytest
from _agent_package import render_daniel_server_with
from _helpers import load_yaml
from _setup_render import CLAUDE_CODE, render_component_text, role_context
from dev.fanout_lib.telemetry import SessionKind
from lib.json_types import as_object
from renderer.renderer_lib.environment import RenderError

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


def directive(unit_text: str, key: str) -> list[str]:
    """Every value assigned to `key`, with systemd's backslash continuations folded in.

    Read off the RENDERED unit. The flags below are plain literals either way, but a value
    that moves into a role default leaves a source-text assertion matching `{{ ... }}`, and a
    pattern that matches nothing passes.
    """
    folded = re.sub(r"\\\n\s*", " ", unit_text)
    return [
        line.split("=", 1)[1].strip()
        for line in folded.splitlines()
        if line.strip().startswith(f"{key}=")
    ]


def test_execstart_passes_spawn_mode_explicitly(unit: str) -> None:
    """Omitting --spawn makes the host prompt on a stdin systemd does not give it."""
    exec_starts = directive(unit, "ExecStart")
    assert len(exec_starts) == 1, f"expected exactly one ExecStart, got {exec_starts}"
    assert "--spawn=" in exec_starts[0], (
        "ExecStart must pass --spawn= explicitly. Without it the host reads a spawn-mode "
        "answer from stdin and hangs under systemd, while the unit still reads active."
    )


def test_execstart_pins_permission_mode(unit: str) -> None:
    """An unpinned permission mode silently inherits whatever the default becomes."""
    assert "--permission-mode" in directive(unit, "ExecStart")[0], (
        "ExecStart must pass --permission-mode; sessions reachable from a phone should not "
        "inherit a default that can change under them."
    )


def test_claude_rc_runs_under_the_redraw_filter_tagged_claude(unit: str) -> None:
    """The filter keeps the redraw out of the journal; the tag keeps `journalctl -t claude` whole."""
    wrapper, claude = directive(unit, "ExecStart")[0].split()[:2]
    shipped = (ROLE_DIR / "component.yml").read_text()
    assert f"{{src: files/claude-rc-drop-redraw.sh, dst: {wrapper}," in shipped
    assert claude.endswith("/.local/bin/claude")
    assert directive(unit, "SyslogIdentifier") == ["claude"]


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


def test_spawned_sessions_carry_the_remote_control_session_kind(unit: str) -> None:
    """Without the label, Remote Control spend sits in the unlabelled bucket."""
    attributes = [
        v.split("=", 1)[1]
        for v in directive(unit, "Environment")
        if v.startswith("OTEL_RESOURCE_ATTRIBUTES=")
    ]
    assert attributes[-1:] == [f"session.kind={SessionKind.REMOTE_CONTROL}"], (
        f"the unit must label its sessions session.kind=remote-control; got {attributes}"
    )


def test_operator_path_carries_fnms_default_node(unit: str) -> None:
    """A session's shell never runs fnm, so without the alias it has no `node`."""
    sys_user = role_context(ROLE_DIR, {})["sys_user"]
    path = [v for v in directive(unit, "Environment") if v.startswith("PATH=")][-1]
    assert f"/home/{sys_user}/.local/share/fnm/aliases/default/bin" in path.split(
        "=", 1
    )[1].split(":"), f"PATH must name the operator's fnm default alias; got {path}"


def test_home_is_set_to_the_real_user(unit: str) -> None:
    """Claude Code is a per-user install and reads its OAuth token from ~/.claude."""
    homes = [v for v in directive(unit, "Environment") if v.startswith("HOME=")]
    assert homes, (
        "the unit must set Environment=HOME= or Claude Code reads the wrong home"
    )
    # The expected home follows the render's account: a hardcoded /home/ubuntu would pass on a host
    # whose sys_user differs.
    moved = render(UNIT, sys_user="someone-else")
    assert (
        "/home/someone-else"
        in [v for v in directive(moved, "Environment") if v.startswith("HOME=")][-1]
    ), f"HOME must be the sys_user's home; got {homes[-1]}"


def test_no_memory_max(unit: str) -> None:
    """A cgroup-wide cap kills every session at once, not the one that overran."""
    assert not directive(unit, "MemoryMax"), (
        "MemoryMax applies to the whole cgroup, so one runaway session would OOM-kill the "
        "host and every other session. Bound the fan-out with claude_code_rc_pytest_workers "
        "instead — capacity bounds session count, not memory (see this role's CLAUDE.md)."
    )


def test_pytest_fanout_is_capped(unit: str) -> None:
    """`-n auto` resolves per-core per RUN, so concurrent runs multiply it unchecked.

    `addopts` in pyproject.toml carries `-n auto`. On daniel-box's 16 cores that is 16
    workers for one run, and nothing caps how many runs the sessions on this host start at
    once: nine concurrent runs put ~144 workers in the cgroup and take all 8 GB
    of the system's swap. xdist reads PYTEST_XDIST_AUTO_NUM_WORKERS before any CPU detection,
    so setting it on the unit bounds every run a session makes while leaving CI at full width.
    """
    assert re.search(
        r"^claude_code_rc_pytest_workers: *\d+", DEFAULTS.read_text(), re.M
    ), "claude_code_rc_pytest_workers is gone from defaults — the fan-out cap is unset"
    workers = as_object(load_yaml(DEFAULTS), "defaults/main.yml")[
        "claude_code_rc_pytest_workers"
    ]
    assert f"Environment=PYTEST_XDIST_AUTO_NUM_WORKERS={workers}" in unit, (
        "the unit must export PYTEST_XDIST_AUTO_NUM_WORKERS; without it a session's "
        "`-n auto` resolves to one worker per core and concurrent runs multiply it"
    )


def test_pytest_fanout_cap_follows_the_variable() -> None:
    """The rejecting half: a hardcoded count would pass the test above and ignore the default."""
    workers = as_object(load_yaml(DEFAULTS), "defaults/main.yml")[
        "claude_code_rc_pytest_workers"
    ]
    rendered = render(UNIT, claude_code_rc_pytest_workers=97)
    assert "Environment=PYTEST_XDIST_AUTO_NUM_WORKERS=97" in rendered, (
        "PYTEST_XDIST_AUTO_NUM_WORKERS must render from claude_code_rc_pytest_workers"
    )
    assert f"PYTEST_XDIST_AUTO_NUM_WORKERS={workers}" not in rendered, (
        "PYTEST_XDIST_AUTO_NUM_WORKERS is hardcoded — changing the default would silently "
        "do nothing"
    )


def test_memory_high_follows_the_variable(unit: str) -> None:
    """MemoryHigh throttles the whole cgroup, so its value is an operational decision.

    Raising it is a trade against the ~13 GB k3s +
    kubepods baseline on this 28 GB box — the throttle stalls whichever cgroup loses the
    race, and the homelab plane is the one that must not. That belongs in defaults where the
    reasoning sits beside the number, not inline in the template.
    """
    assert re.search(
        r"^claude_code_rc_memory_high: *\S+", DEFAULTS.read_text(), re.M
    ), "claude_code_rc_memory_high is gone from defaults — MemoryHigh has no owner"
    high = as_object(load_yaml(DEFAULTS), "defaults/main.yml")[
        "claude_code_rc_memory_high"
    ]
    assert f"MemoryHigh={high}" in unit, f"MemoryHigh must render defaults' {high}"
    rendered = render(UNIT, claude_code_rc_memory_high="97G")
    assert "MemoryHigh=97G" in rendered and f"MemoryHigh={high}" not in rendered, (
        "MemoryHigh is hardcoded — changing claude_code_rc_memory_high would do nothing"
    )


def test_memory_swap_max_bounds_the_cgroups_swap(unit: str) -> None:
    """MemoryHigh throttles rather than caps, and a throttled cgroup's anon pages go to swap.

    With no MemorySwapMax the throttle above therefore has no ceiling: the cgroup can take all
    8 GiB of the host's swap and starve k3s and kubepods.slice while the unit reads
    `active (running)`. Like MemoryHigh, the value is an operational
    trade against the rest of the box, so it renders from defaults rather than the template.
    """
    assert re.search(
        r"^claude_code_rc_memory_swap_max: *\S+", DEFAULTS.read_text(), re.M
    ), (
        "claude_code_rc_memory_swap_max is gone from defaults — MemorySwapMax has no owner"
    )
    swap = as_object(load_yaml(DEFAULTS), "defaults/main.yml")[
        "claude_code_rc_memory_swap_max"
    ]
    assert f"MemorySwapMax={swap}" in unit, (
        f"MemorySwapMax must render defaults' {swap}"
    )
    rendered = render(UNIT, claude_code_rc_memory_swap_max="96G")
    assert (
        "MemorySwapMax=96G" in rendered and f"MemorySwapMax={swap}" not in rendered
    ), (
        "MemorySwapMax is hardcoded — changing claude_code_rc_memory_swap_max would do nothing"
    )


def test_alert_unit_is_the_onfailure_target(unit: str, tmp_path) -> None:
    """The page must name the alert unit the package ships, not a name no host installs."""
    package = render_daniel_server_with(tmp_path)
    shipped = "homelab-claude-rc-alert.service"
    assert f"/usr/lib/systemd/system/{shipped}" in package.files
    assert directive(unit, "OnFailure") == [shipped]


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


def test_the_reap_toggle_gives_the_reaper_back() -> None:
    """The rejecting half: setting the var false must actually remove the line.

    A guard keyed on a variable nothing sets renders the same both ways, which reads exactly
    like a working toggle from the passing side alone.
    """
    assert REAP_ENV not in render(UNIT, **{REAP_VAR: False}), (
        f"{REAP_VAR}: false must drop the Environment line; the reaper is upstream's "
        "protection against a runaway background shell and has to be recoverable"
    )


def test_restart_timer_does_not_start_a_stopped_host() -> None:
    """try-restart, not restart: the weekly update restart must never start a stopped host."""
    assert (TEMPLATES / "claude-rc-restart.service.j2").is_file(), (
        "the weekly restart unit is missing"
    )
    exec_start = directive(render("claude-rc-restart.service.j2"), "ExecStart")[0]
    assert "try-restart" in exec_start, (
        "the restart unit must use `systemctl try-restart`; plain `restart` would start a "
        f"host that claude_code_rc_enabled deliberately keeps stopped. Got: {exec_start}"
    )


def test_sibling_unit_names_render_as_the_packaged_names() -> None:
    """The restart and metrics timers start the `homelab-*` units, with no Ansible-era fallback."""
    restart = directive(render("claude-rc-restart.service.j2"), "ExecStart")[0]
    assert restart.endswith("try-restart homelab-claude-rc.service"), restart
    metrics = directive(render("claude-cgroup-metrics.timer.j2"), "Unit")[0]
    assert metrics == "homelab-claude-cgroup-metrics.service", metrics


def test_enable_flag_also_turns_the_host_off(tmp_path) -> None:
    """The flag must drive both directions, not just the way in.

    A var that only enables leaves no rollback: the host keeps starting at boot after someone
    sets it back to false. The package therefore enables the host and its restart timer only
    while the flag is true.
    """
    assert re.search(r"^claude_code_rc_enabled:", DEFAULTS.read_text(), re.M), (
        "claude_code_rc_enabled is missing from the role defaults"
    )

    def enabled_links(flag: bool) -> dict:
        package = render_daniel_server_with(
            tmp_path / str(flag), claude_code_rc_enabled=flag
        )
        manifest = json.loads(package.files["/usr/lib/homelab/manifest.json"][0])
        return manifest["enable_links"]

    on, off = enabled_links(True), enabled_links(False)
    for unit_name in ("homelab-claude-rc.service", "homelab-claude-rc-restart.timer"):
        assert unit_name in on, f"{unit_name} must be enabled while the flag is true"
        assert unit_name not in off, (
            f"{unit_name} must lose its enable link when claude_code_rc_enabled is false"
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


@pytest.mark.parametrize("uid", [AGENT_UID, 4242])
def test_agent_sessions_reach_their_own_user_bus_and_no_human_home(uid: int) -> None:
    """`systemd-run --user` from a phone session needs /run/user/<uid>/bus, which yes hides.

    `ProtectHome=yes` hides /run/user along with /home, so the agent's sessions failed with
    "Failed to connect to bus: Permission denied". `tmpfs` hides the same directories,
    and BindPaths= re-exposes only the agent's own runtime directory. Every line follows the
    uid variable, so the second uid catches one hardcoded for daniel-box.
    """
    moved = render(UNIT, claude_code_user="claude", claude_code_user_uid=uid)
    assert directive(moved, "ProtectHome") == ["tmpfs"], (
        "ProtectHome must be tmpfs: yes hides the agent's user bus, read-only shows /home"
    )
    assert directive(moved, "BindPaths") == [f"/run/user/{uid}"]
    env = directive(moved, "Environment")
    assert f"XDG_RUNTIME_DIR=/run/user/{uid}" in env
    assert f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus" in env
    # The bind fails the unit's start if its source is missing, so the manager comes first.
    assert f"user@{uid}.service" in directive(moved, "After")
    assert f"user@{uid}.service" in directive(moved, "Wants")


def test_agent_unit_without_a_uid_fails_the_package_render(tmp_path) -> None:
    """No default uid: a guessed one would bind another account's runtime directory.

    Rendered through the host package, whose undefined is strict, rather than `render`.
    """
    with pytest.raises(RenderError, match="'claude_code_user_uid' is undefined"):
        render_daniel_server_with(tmp_path, claude_code_user="claude")


def test_agent_sessions_carry_both_the_owner_and_the_remote_control_kind(
    tmp_path,
) -> None:
    """The agent's settings.json env replaces the unit's OTEL_RESOURCE_ATTRIBUTES wholesale.

    Only a --settings file outranks it, so the agent's unit must pass one that carries
    process.owner beside session.kind, and the package must ship that file.
    """
    package = render_daniel_server_with(
        tmp_path, claude_code_user="claude", claude_code_user_uid=AGENT_UID
    )
    unit_text = package.files["/usr/lib/systemd/system/homelab-claude-rc.service"][
        0
    ].decode()
    flags = directive(unit_text, "ExecStart")[0].split()
    path = flags[flags.index("--settings") + 1]
    settings = json.loads(package.files[path][0])
    assert settings["env"]["OTEL_RESOURCE_ATTRIBUTES"] == (
        f"process.owner=claude,session.kind={SessionKind.REMOTE_CONTROL}"
    )


def test_operator_unit_passes_no_settings_file(unit: str, tmp_path) -> None:
    """--settings drops Remote Control's auto-compact and auto mode, so the operator keeps none."""
    assert "--settings" not in directive(unit, "ExecStart")[0]
    package = render_daniel_server_with(tmp_path)
    assert "/usr/lib/homelab/claude-rc/settings.json" not in package.files


@pytest.mark.parametrize("uid", [1000, 1500])
def test_operator_sessions_reach_the_operators_user_bus(uid: int) -> None:
    """A system unit gets no user-bus variables, so `systemctl --user` reads "No medium found".

    The operator's unit carries no sandbox, but it needs the same two variables as the agent's.
    They follow claude_code_login_uid, so the second uid catches a hardcoded 1000.
    """
    env = directive(render(UNIT, claude_code_login_uid=uid), "Environment")
    assert f"XDG_RUNTIME_DIR=/run/user/{uid}" in env
    assert f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus" in env


def test_operator_unit_neither_starts_nor_waits_for_the_operators_user_manager(
    unit: str,
) -> None:
    """The operator's unit binds nothing, so a late manager fails nothing.

    Wants= would start the operator's manager at boot on a host where the operator does not
    linger. The DECIDED comment at the template's [Unit] section has the reasoning.
    """
    ordering = directive(unit, "Wants") + directive(unit, "After")
    assert [v for v in ordering if v.startswith("user@")] == []

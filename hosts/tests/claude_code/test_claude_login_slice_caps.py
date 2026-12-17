#!/usr/bin/env python3
"""Every Claude Code cap renders from its role variable, and login sessions get the unit's caps.

claude-rc.service's MemoryHigh, MemorySwapMax and PYTEST_XDIST_AUTO_NUM_WORKERS bound only
that unit's own cgroup. A session started with `claude agents` (or a bare `claude`) from an
interactive SSH shell lands in user.slice/user-<uid>.slice/session-<n>.scope instead, which
none of those three touch.

Three artifacts close that gap:

1. `login-slice-caps.conf.j2` — a systemd drop-in on user-<uid>.slice, read by every login
   session's cgroup regardless of how the session started.
2. `pytest-fanout-cap.conf.j2` — an `environment.d` file, read by every user manager, so every
   `systemd-run --user` unit inherits it. No ssh session reads it.
3. `sshd-pytest-cap.conf.j2` — an sshd `SetEnv` drop-in, which reaches every ssh session.

Each renders from the SAME variables the unit uses rather than a second hardcoded number: a
value copied once drifts the moment either place is tuned without the other. `CAPS` holds
every cap line of the unit, these three, and the fleet's parent slice
(`fleet-slice-caps.conf.j2`) to its variable. Each row renders at the default and at a
sentinel, so a hardcoded number fails its row.

Run: uv run pytest hosts/tests/claude_code/test_claude_login_slice_caps.py
"""

import re

import pytest
from _helpers import load_yaml
from _setup_render import CLAUDE_CODE, render_component_text, role_context
from lib.json_types import as_object

from renderer.renderer_lib import host as host_mode

COMPONENT = "claude-code"
ROLE_DIR = CLAUDE_CODE
TEMPLATES = ROLE_DIR / "templates"
DEFAULTS = ROLE_DIR / "defaults" / "main.yml"

RC_UNIT = "claude-rc.service.j2"
SLICE_UNIT = "login-slice-caps.conf.j2"
PYTEST_UNIT = "pytest-fanout-cap.conf.j2"
SSHD_UNIT = "sshd-pytest-cap.conf.j2"
FLEET_CONF = "fleet-slice-caps.conf.j2"
SSHD_DROP_IN = "/etc/ssh/sshd_config.d/20-homelab-claude-pytest-cap.conf"

# (template, rendered line up to its value, variable, sentinel no default holds)
CAPS = (
    (
        RC_UNIT,
        "Environment=PYTEST_XDIST_AUTO_NUM_WORKERS=",
        "claude_code_rc_pytest_workers",
        97,
    ),
    (RC_UNIT, "MemoryHigh=", "claude_code_rc_memory_high", "97G"),
    (RC_UNIT, "MemorySwapMax=", "claude_code_rc_memory_swap_max", "96G"),
    (RC_UNIT, "Slice=", "claude_code_fleet_slice", "claude-fleet.slice"),
    (SLICE_UNIT, "MemoryHigh=", "claude_code_rc_memory_high", "97G"),
    (SLICE_UNIT, "MemorySwapMax=", "claude_code_rc_memory_swap_max", "96G"),
    (
        PYTEST_UNIT,
        "PYTEST_XDIST_AUTO_NUM_WORKERS=",
        "claude_code_rc_pytest_workers",
        97,
    ),
    (
        SSHD_UNIT,
        "SetEnv PYTEST_XDIST_AUTO_NUM_WORKERS=",
        "claude_code_rc_pytest_workers",
        97,
    ),
    (FLEET_CONF, "MemoryHigh=", "claude_code_fleet_memory_high", "97G"),
    (FLEET_CONF, "MemorySwapMax=", "claude_code_fleet_swap_max", "96G"),
    (FLEET_CONF, "CPUWeight=", "claude_code_fleet_cpu_weight", 7),
)
CAP_LINE = re.compile(
    r"^(Environment=PYTEST_XDIST_AUTO_NUM_WORKERS=|SetEnv PYTEST_XDIST_AUTO_NUM_WORKERS="
    r"|PYTEST_XDIST_AUTO_NUM_WORKERS=|MemoryHigh=|MemorySwapMax=|Slice=|CPUWeight=)",
    re.M,
)


def render(template: str, **overrides: object) -> str:
    """One of this role's templates rendered at inventory values, `overrides` on top.

    Through `_setup_render` rather than a synthetic context this module keeps of its own: a
    context written beside the assertions drifts from defaults/main.yml silently, and the
    assertion then checks a number the host never renders (#3202).
    """
    return render_component_text(COMPONENT, template, overrides)


def lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines()]


@pytest.mark.parametrize(
    ("template", "prefix", "variable", "sentinel"),
    CAPS,
    ids=[f"{t}:{v}:{p.split('=')[0]}" for t, p, v, _ in CAPS],
)
def test_each_cap_renders_from_its_variable(
    template: str, prefix: str, variable: str, sentinel: object
) -> None:
    """A hardcoded cap passes a presence check while ignoring the default it should read."""
    default = as_object(load_yaml(DEFAULTS), "defaults/main.yml")[variable]
    assert f"{prefix}{default}" in lines(render(template)), (
        f"{template} must render {prefix}{default} from {variable}"
    )
    moved = lines(render(template, **{variable: sentinel}))
    assert f"{prefix}{sentinel}" in moved and f"{prefix}{default}" not in moved, (
        f"{prefix} in {template} is hardcoded — changing {variable} would do nothing"
    )


def test_the_table_holds_every_cap_line_its_templates_render() -> None:
    """A cap line added to one of these templates with no row here goes untested."""
    for template in sorted({row[0] for row in CAPS}):
        rendered = {m.group(1) for m in CAP_LINE.finditer(render(template))}
        assert rendered == {p for t, p, _, _ in CAPS if t == template}, template


def test_both_login_cap_templates_still_exist() -> None:
    """`render` fails on a missing template with its path; this says what losing it MEANS."""
    assert (TEMPLATES / SLICE_UNIT).is_file(), (
        f"{SLICE_UNIT} is missing — the login-slice drop-in is gone"
    )
    assert (TEMPLATES / PYTEST_UNIT).is_file(), (
        f"{PYTEST_UNIT} is missing — the login-session pytest cap is gone"
    )


def test_slice_has_no_memory_max() -> None:
    """MemoryMax on a login-session slice would kill every process in every session at once,
    including the SSH connection running the deploy — the same reasoning the RC unit's
    CLAUDE.md gives for never setting it there."""
    rendered = render(SLICE_UNIT)
    assert not re.search(r"^MemoryMax=", rendered, re.M), (
        "MemoryMax applies to the whole slice: it would OOM-kill every login session for "
        "this user at once, including the one running the deploy"
    )


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_each_host_package_ships_the_sshd_cap_and_reloads_sshd(host: str) -> None:
    """sshd reads a drop-in only at its reload, and keeps the first SetEnv it reads."""
    package = host_mode.render_host(host)
    assert package.activations[SSHD_DROP_IN] == "reload:ssh.service"
    shipped = sorted(
        path
        for path, (body, *_) in package.files.items()
        if path.startswith("/etc/ssh/sshd_config.d/") and b"SetEnv" in body
    )
    assert shipped == [SSHD_DROP_IN], (
        f"{host}: only the pytest cap may set SetEnv: {shipped}"
    )


def test_login_uids_defaults_to_the_one_login_uid() -> None:
    assert role_context(ROLE_DIR)["claude_code_login_uids"] == [1000]
    renumbered = role_context(ROLE_DIR, {"claude_code_login_uid": 1500})
    assert renumbered["claude_code_login_uids"] == [1500]

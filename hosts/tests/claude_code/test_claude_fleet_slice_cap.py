#!/usr/bin/env python3
"""The Claude fleet's memory bound must be ONE number on ONE cgroup, not two that look like one.

claude-rc.service and user-<uid>.slice must not both render `claude_code_rc_memory_high`.
Sharing a variable is not sharing a cap — they are cgroup siblings under different parents
(system.slice and user.slice), so neither sees the other's usage and the fleet's real
throttle point is the SUM: 16G of anon plus 4G of swap on a 28 GiB box that also runs k3s
and Longhorn.

Both planes nest under one parent slice that carries the single derived bound
(`templates/fleet-slice-caps.conf.j2` on user.slice, plus `Slice=` on the RC unit), leaving
the per-plane caps as sub-bounds. `user-<uid>.slice` itself cannot be reparented —
systemd.slice(5) derives a slice's parent from its NAME — so the unit we do control is the
one that moves. This module pins the parts of that shape a future edit could quietly undo:

1. The parent's caps render from no plane's variable. `CAPS` in
   `test_claude_login_slice_caps.py` holds them, and the RC unit's `Slice=`, to the FLEET
   variables.
2. Every per-plane cap is within the fleet bound on each host.

Run: uv run pytest hosts/tests/claude_code/test_claude_fleet_slice_cap.py
"""

import re

import pytest
from _setup_render import CLAUDE_CODE, render_component_text
from lib.estate import host_vars

COMPONENT = "claude-code"
ROLE_DIR = CLAUDE_CODE
DEFAULTS = ROLE_DIR / "defaults" / "main.yml"

FLEET_CONF = "fleet-slice-caps.conf.j2"
RC_UNIT = "claude-rc.service.j2"

# Asserted present first, so a rename that empties the parse fails here rather than passing an all()
# over nothing.
REQUIRED_VARS = frozenset(
    {
        "claude_code_fleet_slice",
        "claude_code_fleet_memory_high",
        "claude_code_fleet_memory_max",
        "claude_code_fleet_swap_max",
        "claude_code_rc_memory_high",
        "claude_code_rc_memory_swap_max",
    }
)

# The per-plane cap -> the fleet cap it must sit under.
SUB_BOUNDS = {
    "claude_code_rc_memory_high": "claude_code_fleet_memory_high",
    "claude_code_rc_memory_swap_max": "claude_code_fleet_swap_max",
}

_SUFFIXES = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def to_bytes(value: object) -> int:
    """Parse a systemd memory size ("12G", "512M", "8589934592") into bytes.

    systemd's own suffixes are powers of 1024 (systemd.syntax: K/M/G/T are binary), so this
    reads 12G as 12 GiB, matching what the kernel writes into memory.high.
    """
    text = str(value).strip()
    match = re.fullmatch(r"(\d+)([KMGT])?", text)
    assert match, f"{value!r} is not a systemd memory size"
    return int(match.group(1)) * _SUFFIXES.get(match.group(2) or "", 1)


def render(template: str, **overrides: object) -> str:
    """One of this role's templates rendered at inventory values, `overrides` on top."""
    return render_component_text(COMPONENT, template, overrides)


@pytest.fixture(scope="module")
def defaults() -> dict[str, object]:
    from lib import yaml_fast
    from lib.json_types import as_object

    parsed: dict = as_object(
        yaml_fast.safe_load(DEFAULTS.read_text()), "defaults/main.yml"
    )
    missing = REQUIRED_VARS - set(parsed)
    assert not missing, (
        f"defaults/main.yml no longer defines {sorted(missing)} — the fleet bound has no "
        "owner, and every comparison below would pass over an empty set"
    )
    return parsed


def test_parent_cpu_weight_ranks_below_system_slice(
    defaults: dict[str, object],
) -> None:
    """system.slice, where k3s runs, carries k3s_system_slice_cpu_weight from k3s-server."""
    from lib import yaml_fast
    from lib.json_types import as_object
    from lib.repo_paths import K3S_DEFAULTS

    weight = defaults["claude_code_fleet_cpu_weight"]
    k3s_defaults: dict = as_object(
        yaml_fast.safe_load(K3S_DEFAULTS.read_text()), "k3s defaults/main.yml"
    )
    system_slice = k3s_defaults["k3s_system_slice_cpu_weight"]
    assert int(str(weight)) < int(system_slice), (
        f"a fleet weight of {weight} ranks the sessions level with or above k3s, so a test "
        "fan-out can starve etcd"
    )
    assert "CPUQuota=" not in render(FLEET_CONF)


def test_the_soft_bound_sits_under_the_hard_one(defaults: dict[str, object]) -> None:
    """At or above it, page cache alone reaches the hard limit and ClaudeCgroupMemoryEvent fires."""
    assert to_bytes(defaults["claude_code_fleet_memory_high"]) < to_bytes(
        defaults["claude_code_fleet_memory_max"]
    )


@pytest.mark.parametrize(
    ("host", "limit"), [("daniel-box", "14G"), ("daniel-server", "infinity")]
)
def test_only_daniel_box_has_a_hard_limit(host: str, limit: str) -> None:
    from renderer.renderer_lib import host as host_mode

    drop_in = "/usr/lib/systemd/system/user.slice.d/homelab-claude-fleet-caps.conf"
    text = host_mode.render_host(host).files[drop_in][0].decode()
    assert re.findall(r"^MemoryMax=(.*)$", text, re.M) == [limit]


def planes_over_the_fleet(merged_vars: dict) -> list[str]:
    """The plane caps in `merged_vars` that exceed the fleet cap they sit under."""
    return [
        plane_var
        for plane_var, fleet_var in SUB_BOUNDS.items()
        if to_bytes(merged_vars[plane_var]) > to_bytes(merged_vars[fleet_var])
    ]


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_every_plane_cap_is_within_its_hosts_fleet_bound(
    host: str, defaults: dict[str, object]
) -> None:
    """A plane cap above the fleet's can never be reached, so it means the fleet's number.

    Each host's vars go over the defaults, because daniel-server overrides the fleet caps.
    """
    assert planes_over_the_fleet({**defaults, **host_vars(host)}) == []


def test_the_sub_bound_check_rejects_a_lowered_server_fleet_cap(
    defaults: dict[str, object],
) -> None:
    server = {**defaults, **host_vars("daniel-server")}
    lowered = {**server, "claude_code_fleet_memory_high": "6G"}
    assert planes_over_the_fleet(lowered) == ["claude_code_rc_memory_high"]


# kubelet's ceiling for a burstable pod (pkg/kubelet/qos/policy.go). A best-effort pod gets 1000.
BURSTABLE_POD_MAX_OOM_SCORE_ADJ = 999
OOM_CARRIERS = (
    RC_UNIT,
    "fleet-user-manager-oom.conf.j2",
)


def user_manager_drop_in(uid: int) -> str:
    return f"/usr/lib/systemd/system/user@{uid}.service.d/homelab-claude-fleet-oom.conf"


def oom_score_adjust(rendered: str) -> int:
    (value,) = re.findall(r"^OOMScoreAdjust=(-?\d+)$", rendered, re.M)
    return int(value)


@pytest.mark.parametrize("template", OOM_CARRIERS)
def test_a_global_oom_ranks_each_fleet_process_above_every_burstable_pod(
    template: str,
) -> None:
    """At 0 the kernel's badness score favours a pod as the victim of fleet pressure."""
    assert oom_score_adjust(render(template)) > BURSTABLE_POD_MAX_OOM_SCORE_ADJ
    assert oom_score_adjust(render(template, claude_code_fleet_oom_score_adjust=7)) == 7


# daniel-box's claude_code_login_uids is empty, yet its fan-out and background jobs run as 1000, so
# 1000 is in the fleet on both hosts.
@pytest.mark.parametrize("host", ["daniel-server", "daniel-box"])
def test_each_fleet_uids_user_manager_gets_the_oom_drop_in_and_no_restart(
    host: str,
) -> None:
    """A user unit, such as a fan-out batch, inherits its user manager's value.

    Named anything but 50-homelab.conf, so reconcile takes it without restarting the manager,
    which would end every session that user runs.
    """
    import json

    from renderer.renderer_lib import host as host_mode

    files = host_mode.render_host(host).files
    uids = (1000, 900)
    for uid in uids:
        drop_in = user_manager_drop_in(uid)
        assert drop_in in files, f"{host} ships no {drop_in}"
        text = files[drop_in][0].decode()
        assert re.search(r"^\[Service\]\nOOMScoreAdjust=", text, re.M)
        assert oom_score_adjust(text) > BURSTABLE_POD_MAX_OOM_SCORE_ADJ
    units = json.loads(files["/usr/lib/homelab/manifest.json"][0])["units"]
    assert not {f"user@{uid}.service" for uid in uids} & set(units)


def operator_zshenv(host: str) -> str:
    """The block `host`'s package writes into /etc/zsh/zshenv.

    zsh reads zshenv for `ssh host cmd` and for the desktop app, and zprofile only for a login.
    """
    from renderer.renderer_lib import host as host_mode

    package = host_mode.render_host(host)
    (edit,) = [
        e
        for e in package.lines
        if e["path"] == "/etc/zsh/zshenv" and "oom_score_adj" in e["marker"]
    ]
    # The arm would create a missing /etc/zsh 0700, so zsh has to install the file first.
    assert "zsh" in package.depends
    return edit["block"]


@pytest.mark.parametrize("source", ["daniel-server", "daniel-box", "agent-profile"])
def test_every_ssh_shell_raises_the_oom_score_of_what_it_starts(
    source: str, tmp_path
) -> None:
    """An ssh session inherits sshd's 0, which a global OOM ranks below every pod's."""
    from lib.proc_testing import run

    startup = tmp_path / "startup"
    startup.write_text(
        render("agent-user-profile.j2")
        if source == "agent-profile"
        else operator_zshenv(source)
    )
    child = run(
        [
            "sh",
            "-c",
            'cat /proc/self/oom_score_adj && . "$1" && cat /proc/self/oom_score_adj',
            "-",
            str(startup),
        ],
        check=True,
    )
    before, after = map(int, child.stdout.split())
    if before > BURSTABLE_POD_MAX_OOM_SCORE_ADJ:
        pytest.skip(
            f"pytest already runs at oom_score_adj {before}, which an unprivileged "
            "process cannot lower, so the write would change nothing to observe"
        )
    assert after > BURSTABLE_POD_MAX_OOM_SCORE_ADJ

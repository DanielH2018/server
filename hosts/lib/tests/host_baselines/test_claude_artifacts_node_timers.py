"""The artifacts node's peer sync and OTLP-door heartbeat ship in daniel-box's package.

The package ships each as a `homelab-*` timer on `artifacts_k8s_node` alone and creates the
directories the artifacts pod mounts.

Run: uv run pytest hosts/lib/tests/host_baselines/test_claude_artifacts_node_timers.py
"""

import re

import pytest

from lib.render_context import render_context
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib import host as host_mode
from _setup_render import CLAUDE_CODE

ARTIFACTS = K8S_ROLES / "artifacts"
UNITS = "/usr/lib/systemd/system"
TMPFILES = "/usr/lib/tmpfiles.d/homelab-artifacts.conf"

TIMERS = {
    "homelab-sync-artifacts": (
        "/usr/lib/homelab/sync-artifacts",
        "sync-artifacts",
        "claude_code_artifacts_sync_minute",
    ),
    "homelab-claude-otel-health": (
        "/usr/lib/homelab/claude-otel-health",
        "claude-otel-health",
        "claude_code_telemetry_health_minute",
    ),
}


@pytest.fixture(scope="module")
def box() -> dict[str, tuple[bytes, int]]:
    return host_mode.render_host("daniel-box").files


def _text(files: dict, path: str) -> str:
    return files[path][0].decode()


@pytest.mark.parametrize("name", sorted(TIMERS))
def test_each_timer_runs_its_script_as_the_sys_user_with_its_tag(box, name):
    script, tag, _ = TIMERS[name]
    unit = _text(box, f"{UNITS}/{name}.service")
    assert script in box
    assert f"ExecStart={script}\n" in unit
    assert "User=ubuntu\n" in unit
    assert f"SyslogIdentifier={tag}\n" in unit
    # Nothing is left to push to, so the unit loads no credential.
    assert "LoadCredential" not in unit


@pytest.mark.parametrize("name", sorted(TIMERS))
def test_each_timer_fires_on_the_period_its_script_derives_its_deadline_from(box, name):
    minute = render_context(CLAUDE_CODE)[TIMERS[name][2]]
    every_n = re.fullmatch(r"\*/(\d+)", minute)
    assert every_n, minute
    timer = _text(box, f"{UNITS}/{name}.timer")
    assert f"OnCalendar=*-*-* *:00/{every_n.group(1)}:00\n" in timer


def test_the_package_creates_every_directory_the_artifacts_pod_mounts(box):
    ctx = render_context(ARTIFACTS)
    lines = {
        tuple(line.split()[1:5])
        for line in _text(box, TMPFILES).splitlines()
        if line.startswith("d ")
    }
    expected = {
        (ctx["artifacts_host_dir"], "0750", "ubuntu", "ubuntu"),
        (ctx["artifacts_stars_dir"], "0755", "ubuntu", "ubuntu"),
        ("/var/lib/node-exporter-textfile", "2775", "root", "ubuntu"),
    } | {
        (f"{ctx['artifacts_peer_dir']}/{peer['name']}", "0750", "ubuntu", "ubuntu")
        for peer in ctx["artifacts_peer_sources"]
    }
    assert expected <= lines, lines
    sync = _text(box, f"{UNITS}/homelab-sync-artifacts.service")
    assert f"ExecStartPre=+/usr/bin/systemd-tmpfiles --create {TMPFILES}\n" in sync


def test_only_the_artifacts_node_ships_them():
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`sync-artifacts`, a mirror of another host's tree)
    server = host_mode.render_host("daniel-server").files
    shipped = [
        path for path in server if "sync-artifacts" in path or "otel-health" in path
    ]
    assert shipped == []
    assert TMPFILES not in server

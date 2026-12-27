#!/usr/bin/env python3
"""The restart broker as the claude-code host component ships it.

The design is docs/claude/sessions/claude-agent-user.md, "The restart allowlist". The broker's own behaviour is
tested beside it, in hosts/components/claude-code/tests/test_claude_restart.py.

Run: uv run pytest hosts/tests/claude_code/test_claude_restart_broker.py
"""

import json
import os
import re
import subprocess
import sys

import pytest
from _setup_render import CLAUDE_CODE, render_component_text
from lib import yaml_fast
from lib.json_types import as_object
from renderer.renderer_lib import host as host_mode

UNIT = "claude-restart@.service.j2"
CONFIG = "claude-restart-config.json.j2"
RULE = "50-claude-restart.rules.j2"


def config(overrides: dict | None = None) -> dict:
    return json.loads(render_component_text("claude-code", CONFIG, overrides))


def test_the_unit_passes_only_its_instance_to_the_root_script() -> None:
    text = re.sub(r"\\\n\s*", " ", render_component_text("claude-code", UNIT))
    (start,) = [line for line in text.splitlines() if line.startswith("ExecStart=")]
    assert start.endswith("/opt/claude-restart/claude_restart.py %i")
    assert start.count("%") == 1
    assert "User=" not in text
    assert "OnFailure=homelab-alert@%n.service" in text


def test_an_inventory_value_cannot_list_a_workload_or_raise_a_cap() -> None:
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`homelab-claude-restart@`, a restart of one allowlisted Deployment)
    raised = {
        "restart_allowlist": {
            "traefik": {"namespace": "homelab", "deployment": "traefik"}
        },
        "claude_code_restart_allowlist": {"traefik": {}},
        "restart_daily_cap": 99,
        "restart_workload_cooldown_s": 1,
    }
    moved = config(raised)
    assert (moved["daily_cap"], moved["workload_cooldown_s"]) == (3, 86400)
    assert moved == config()


def test_the_broker_ships_only_behind_its_toggle() -> None:
    """The off switch of a unit that runs as root: an operator who disarms it reads it as gone."""
    spec: dict = as_object(
        yaml_fast.safe_load((CLAUDE_CODE / "component.yml").read_text()),
        "component.yml",
    )
    entries = [e for e in spec["files"] if "claude-restart" in e["dst"]]
    assert entries
    assert all("claude_code_restart_enabled" in e["when"] for e in entries)


def test_the_shipped_broker_imports_from_the_package_layout_alone(tmp_path) -> None:
    files = host_mode.render_host("daniel-box").files
    for dst, (body, _mode) in files.items():
        if dst.startswith("/opt/claude-restart/") or dst in {
            "/usr/lib/homelab/host_lib.py",
            "/usr/lib/homelab/weekly_window.py",
        }:
            target = tmp_path / dst.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
    # `-S` drops the venv's `.pth`, so only the package's files resolve the script's imports. The
    # staged /usr/lib/homelab stands in for the host's, which the script appends after its own.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(tmp_path / "usr/lib/homelab")
    proc = subprocess.run(
        [
            sys.executable,
            "-S",
            str(tmp_path / "opt/claude-restart/claude_restart.py"),
            "--help",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr


def rule_pattern() -> re.Pattern:
    (found,) = re.findall(
        r"!/(\^[^/]+\$)/\.test\(", render_component_text("claude-code", RULE)
    )
    return re.compile(found)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("homelab-claude-restart@docs.service", True),
        ("homelab-claude-restart@docs --all.service", False),
        ("homelab-claude-restart@docs.service.d", False),
        ("x-homelab-claude-restart@docs.service", False),
    ],
)
def test_the_rule_admits_only_the_broker_in_the_scripts_name_shape(
    name, expected
) -> None:
    assert bool(rule_pattern().search(name)) is expected


def test_only_the_triage_controller_may_start_the_broker_and_only_start_it() -> None:
    """The operator's 2026-11-20 ruling: the controller, never `claude` or the session user."""
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`homelab-claude-restart@`, a restart of one allowlisted Deployment)
    rendered = render_component_text("claude-code", RULE)
    users = re.findall(r'subject\.user !== "([^"]+)"', rendered)
    assert users == ["claude-triage-ctl"]
    assert 'action.lookup("verb") !== "start"' in rendered
    assert rendered.count("polkit.Result.YES") == 1
    # The rule's instance shape is the script's NAME, so polkit admits no name the script would call
    # malformed.
    script = (CLAUDE_CODE / "files" / "claude_restart.py").read_text()
    (name,) = re.findall(r'^NAME = re\.compile\(r"\^(.+)\$"\)$', script, re.MULTILINE)
    assert rule_pattern().pattern == rf"^homelab-claude-restart@{name}\.service$"

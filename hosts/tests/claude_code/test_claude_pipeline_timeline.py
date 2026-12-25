#!/usr/bin/env python3
"""claude-pipeline-timeline snapshots the PR timeline daily, before its journal inputs rotate (#5661).

The joiner is `scripts/dev/pipeline_timeline.py`, tested in
`scripts/dev/tests/ci/test_pipeline_timeline.py`. This module pins what that test cannot see
about the unit:

1. The command. A window of days and the daniel-server pull, because a bare run reads seven
   days and no server records, which is the hand-run gap the timer closes.
2. The failure path. The unit pages through `OnFailure=` and the textfile rule watches it.
3. The arming. True only on daniel-box, and false must remove the units, not leave a timer.

Run: uv run pytest hosts/tests/claude_code/test_claude_pipeline_timeline.py
"""

import re

from _agent_package import render_daniel_server_with
from _helpers import load_yaml, REPO
from _setup_render import CLAUDE_CODE, component_check, render_component_text
from lib.estate import host_vars
from lib.json_types import as_object

ROLE = CLAUDE_CODE
DEFAULTS: dict = as_object(
    load_yaml(ROLE / "defaults" / "main.yml"), "defaults/main.yml"
)
SERVICE = "claude-pipeline-timeline.service.j2"
TIMER = "claude-pipeline-timeline.timer.j2"
KEY = "claude_code_pipeline_timeline_enabled"


def _render(template: str = SERVICE, **overrides: object) -> str:
    return render_component_text("claude-code", template, overrides)


def test_the_unit_runs_the_joiner_over_a_window_with_the_server_pull():
    unit = _render()
    assert re.search(
        r"^ExecStart=\S*uv run .*scripts/dev/pipeline_timeline\.py "
        r"--days 3 --pull-reviews daniel-server$",
        unit,
        re.M,
    )
    assert re.search(r"^User=ubuntu$", unit, re.M)
    assert re.search(r"^SyslogLevel=notice$", unit, re.M), (
        "the run's summary is dropped by a journald that stores notice and above"
    )


def test_a_failed_run_pages_and_a_clean_one_writes_the_heartbeat():
    unit = _render()
    assert "OnFailure=homelab-alert@%n.service" in unit
    assert "write_check_textfile claude-pipeline-timeline 1" in unit


def test_the_timer_runs_daily_by_default():
    assert "OnUnitActiveSec=1440min" in _render(TIMER)


def test_the_window_survives_a_missed_run():
    days = DEFAULTS["claude_code_pipeline_timeline_days"]
    every = component_check("claude-code", "claude-pipeline-timeline")["every"]
    interval_days = int(every.removesuffix("min")) / 1440
    assert days > interval_days, "a missed run would leave a day outside every window"


def test_armed_only_on_daniel_box_and_disarming_drops_the_units(tmp_path):
    assert DEFAULTS[KEY] is False
    assert host_vars("daniel-box").get(KEY) is True
    assert not host_vars("daniel-server").get(KEY, False)

    on = render_daniel_server_with(tmp_path / "on", **{KEY: True})
    off = render_daniel_server_with(tmp_path / "off", **{KEY: False})
    for unit in (
        "/usr/lib/systemd/system/homelab-claude-pipeline-timeline.timer",
        "/usr/lib/systemd/system/homelab-claude-pipeline-timeline.service",
    ):
        assert unit in on.files
        assert unit not in off.files, (
            "disarming must drop the units, or a stale timer keeps running"
        )


def test_the_host_component_ships_both_templates():
    component = (
        REPO / "hosts" / "components" / "claude-code" / "component.yml"
    ).read_text()
    for name in (SERVICE, TIMER):
        assert f"src: templates/{name}" in component, f"{name} is not shipped"


def test_the_contract_section_names_the_unit():
    doc = (ROLE / "CLAUDE.md").read_text()
    assert re.search(
        r"^## Autonomous-role contract \(`claude-pipeline-timeline`", doc, re.M
    )

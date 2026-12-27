"""The poller counts each fall `POLL_ROUTES` has no key for, for `backprop.py triage` to read."""

from pathlib import Path

import claude_triage_poll as poll
import pytest
from _setup_render import render_component_text
from _triage_poll_world import falls, poll_once, reads, write_config


@pytest.mark.parametrize(
    "file, metric",
    [
        (poll.UNROUTED_FILE, poll.UNROUTED_METRIC),
        (poll.UNDIAGNOSED_FILE, poll.UNDIAGNOSED_METRIC),
    ],
)
def test_the_unit_publishes_each_file_and_series_the_poller_writes(
    file, metric
) -> None:
    config = render_component_text("claude-code", "claude-triage-config.env.j2")
    state_dir = dict(line.split("=", 1) for line in config.splitlines() if "=" in line)[
        "STATE_DIR"
    ]
    unit = render_component_text("claude-code", "claude-triage-poll.service.j2")
    # publish-textfile copies the series named with its prefix to `${prefix%_}.prom`.
    stem = file.removesuffix(".prom")
    assert (
        f"ExecStopPost=-+/bin/sh /usr/lib/homelab/publish-textfile {stem}_ "
        f"{state_dir}/{file}"
    ) in unit.splitlines()
    assert metric.startswith(f"{stem}_")
    component = Path(poll.__file__).parents[1] / "component.yml"
    published = f"path: /var/lib/node-exporter-textfile/{file}"
    assert published in component.read_text()


@pytest.mark.parametrize("mode", ["armed", "shadow"])
def test_an_unlisted_fall_is_counted_in_shadow_and_armed_mode(tmp_path, mode) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    config = write_config(tmp_path, mode)
    read = reads([], falls("RegistryGc"), [], falls("RegistryGc"))
    for _ in range(4):
        assert poll_once(config, read, []) == 0
    prom = (tmp_path / "state" / poll.UNROUTED_FILE).read_text().splitlines()
    assert f"# TYPE {poll.UNROUTED_METRIC} counter" in prom
    assert prom[-1] == f'{poll.UNROUTED_METRIC}{{alertname="RegistryGc",service=""}} 2'

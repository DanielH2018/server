"""The poller counts each fall `POLL_ROUTES` has no key for, for `backprop.py triage` to read."""

import json
from datetime import UTC, datetime
from pathlib import Path

import claude_triage_poll as poll
import pytest
from _setup_render import render_component_text

T0 = datetime(2026, 10, 15, 18, 30, tzinfo=UTC).timestamp()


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


def _config(tmp_path, mode: str) -> str:
    (tmp_path / "state" / "inbox").mkdir(parents=True)
    path = tmp_path / "poll.cfg"
    path.write_text(
        f"STATE_DIR={tmp_path / 'state'}\nPOLL_MODE={mode}\nPROM_URLS=http://loopback\n"
        f"POLL_STREAK=1\nPOLL_ROUTES={json.dumps({'Memory': 'triage'})}\n"
        "RESTART_SERVICES=[]\n"
    )
    return str(path)


@pytest.mark.parametrize("mode", ["armed", "shadow"])
def test_an_unlisted_fall_is_counted_in_shadow_and_armed_mode(tmp_path, mode) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    fall = [{"metric": {"alertname": "RegistryGc"}, "value": [T0, "1"]}]
    polls = iter([[], fall, [], fall])

    def read(base, query, refusal_expected=False):
        return next(polls) if query == poll.ALERTS_QUERY else [{"value": [T0, "86400"]}]

    config = _config(tmp_path, mode)
    for _ in range(4):
        assert (
            poll.main(
                ["claude_triage_poll.py"], config, read, lambda _: None, lambda: T0
            )
            == 0
        )
    prom = (tmp_path / "state" / poll.UNROUTED_FILE).read_text().splitlines()
    assert f"# TYPE {poll.UNROUTED_METRIC} counter" in prom
    assert prom[-1] == f'{poll.UNROUTED_METRIC}{{alertname="RegistryGc",service=""}} 2'


def test_only_a_fall_the_table_has_no_key_for_is_counted() -> None:
    down = {
        "alert:Gc:": {"monitor": "Gc", "service": ""},
        "alert:Quiet:": {"monitor": "Quiet", "service": ""},
        "alert:Probe:docs": {"monitor": "Probe", "service": "docs"},
        "alert:Probe:unmapped": {"monitor": "Probe", "service": "unmapped"},
    }

    def advance(state):
        routes, restartable = {"Quiet": "none"}, frozenset({"docs"})
        return poll.step(
            state, down, False, False, T0, 2, 3, routes, set(), restartable
        )

    state, _ = advance({"baseline": True})
    state, episodes = advance(state)
    assert len([e for e in episodes if e.get("skipped")]) == 4
    assert state["unrouted"] == {"Gc\t": 1}


def test_a_label_value_is_escaped_for_the_exposition_format() -> None:
    assert poll.unrouted_textfile({'a"b\t\\x': 1}).splitlines()[-1] == (
        f'{poll.UNROUTED_METRIC}{{alertname="a\\"b",service="\\\\x"}} 1'
    )

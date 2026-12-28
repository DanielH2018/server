"""The run loop: what a cycle logs, how a gate row skips its dependents, and the heartbeat.

A row that cannot reach B2 or the WAN must report "cannot tell", never "down" — otherwise one
unreachable dependency fires every row that reads it at once. These tests drive `run_once()` end
to end with a fake source and a fake export, so they fail when the wiring changes rather than
when the logic does. The gate column's membership is `test_check_table.py`, and the exporter
suppression is `test_check_exporters.py`.
"""

from dataclasses import replace

import os
from pathlib import Path

import pytest

import bridge.common
import check
import registry
from _fake_sources import FakeExport, FakeSources, as_body, mk
from bridge.types import Check


def test_touch_heartbeat_writes_refreshes_and_never_raises(tmp_path):
    hb = tmp_path / "heartbeat"
    bridge.common.touch_heartbeat(str(hb))
    assert hb.exists()
    first = hb.stat().st_mtime
    os.utime(hb, (first - 100, first - 100))  # backdate, then refresh
    bridge.common.touch_heartbeat(str(hb))
    assert hb.stat().st_mtime > first - 100
    # A failed heartbeat must not kill the loop.
    bridge.common.touch_heartbeat("/nonexistent-dir/heartbeat")


def _quiet_cycle(cfg, checks, capsys):
    """One run_once over `checks`; returns what it logged."""
    cfg = replace(cfg, CHECKS_ONLY=frozenset(), CHECKS_SKIP=frozenset())
    check.run_once(cfg, FakeSources(), checks)
    return capsys.readouterr().out


def test_a_cycle_logs_down_verdicts_and_one_summary_not_each_up(cfg, capsys):
    """The pod's ~50 OK lines per cycle would bury the DOWN ones."""
    first, second = [
        e
        for e in registry.build_checks()
        if e.name not in check.LOGGED_WHEN_UP and e.name not in check.GATE_SKIP
    ][:2]
    out = _quiet_cycle(
        cfg,
        [
            replace(first, fn=mk([], first.name), gate=None),
            replace(second, fn=lambda _cfg, _src: (False, "over threshold"), gate=None),
        ],
        capsys,
    )
    assert "OK  " not in out
    assert f"DOWN {second.name} - over threshold" in out
    assert "CYCLE 1 up, 1 down, 0 skipped" in out


@pytest.mark.parametrize(
    "name, needle, msg",
    [
        ("b2_storage", "B2 storage", "B2 storage 1.0 GB of 10.0 GB"),
        ("r2_usage", "R2 month-to-date", "R2 month-to-date: storage 1.00/10 GB (10%)"),
    ],
)
def test_every_dashboard_parsed_check_is_logged_when_up(cfg, capsys, name, needle, msg):
    """The Longhorn Storage B2 and R2 panels regex each check's up line out of this pod's log."""
    board = (
        Path(__file__).resolve().parents[3]
        / "observability/files/dashboards/Infrastructure/longhorn-storage.json"
    ).read_text()
    assert f'{{container=\\"monitor-bridge\\"}} |= \\"{needle}\\"' in board
    entry = next(e for e in registry.build_checks() if e.name == name)
    out = _quiet_cycle(
        cfg,
        [replace(entry, fn=lambda _cfg, _src: (True, msg), gate=None)],
        capsys,
    )
    assert f"OK   {name} - {msg}" in out


def test_an_up_note_naming_a_never_pinged_check_is_logged(cfg, capsys):
    """The log line is the only place a clean row's note can be read."""
    entry = next(e for e in registry.build_checks() if e.name == "healthchecks_drift")
    msg = "Healthchecks.io console matches the doc (1 checks) (never pinged: a-slug)"
    out = _quiet_cycle(
        cfg,
        [replace(entry, fn=lambda _cfg, _src: (True, msg), gate=None)],
        capsys,
    )
    assert f"OK   healthchecks_drift - {msg}" in out


# The registry: gate rows first, each row carrying its gate


def _gated_cycle(cfg, gate, result):
    """One cycle: `gate` as a row reporting `result`, a row behind it, and one behind nothing.

    Returns (ran, exported): the names whose body ran, and {name: verdict} the exporter got.
    """
    ran = []
    export = FakeExport()
    check.run_once(
        cfg,
        FakeSources(prom_vector=lambda q: []),
        [
            Check(gate, as_body(result)),
            Check("behind", mk(ran, "behind"), gate),
            Check("free", mk(ran, "free")),
        ],
        export=export,
    )
    return ran, export.verdicts


@pytest.mark.parametrize("gate", sorted(check.GATE_SKIP))
def test_a_down_gate_skips_its_dependents_and_exports_zero_for_both(cfg, gate, capsys):
    """One page for the outage, not one per dependent — and not zero."""
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Gates and hysteresis
    ran, exported = _gated_cycle(cfg, gate, (False, "gate says down"))
    assert ran == ["free"]
    # The gate's own gauge reads 0 and pages through its rule. The dependent's body never ran,
    # its gauge reads 0 too, and Alertmanager's inhibit rule holds its page behind the gate's.
    assert exported == {gate: False, "behind": False, "free": True}
    assert "CYCLE 1 up, 1 down, 1 skipped" in capsys.readouterr().out


@pytest.mark.parametrize("gate", sorted(check.GATE_SKIP))
def test_a_gate_that_is_up_skips_nothing(cfg, gate):
    ran, exported = _gated_cycle(cfg, gate, (True, "gate says up"))
    assert ran == ["behind", "free"]
    assert exported == {gate: True, "behind": True, "free": True}


def test_a_raising_gate_probe_is_a_down_gate(cfg):
    """The real outage path: the probe raises rather than returning a pair."""
    ran, exported = _gated_cycle(
        cfg, "wan_reachable", RuntimeError("name resolution failed")
    )
    assert ran == ["free"]
    assert exported["wan_reachable"] is False

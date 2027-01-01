"""Health verdicts for n8n."""

from datetime import datetime, timezone, timedelta

from dataclasses import replace


import checks.service
from _fake_sources import FakeSources
from bridge.types import CheckResult


N8N_NOW = datetime(2026, 6, 8, 12, 0, 0, tzinfo=timezone.utc)
N8N_ISO = N8N_NOW.isoformat()  # check_n8n gets the same instant, not wall time


def _n8n_ago(minutes):
    return (N8N_NOW - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _workflows(*items):
    """items: (id, name, active) tuples -> n8n /workflows payload."""
    return {"data": [{"id": i, "name": n, "active": a} for i, n, a in items]}


def _errors(*items):
    """items: (exec_id, workflowId, ago_min) tuples -> n8n /executions?status=error payload."""
    return {
        "data": [
            {"id": eid, "workflowId": w, "status": "error", "stoppedAt": _n8n_ago(m)}
            for eid, w, m in items
        ]
    }


def _run(wf, ex, state, window_s=7200):
    return checks.service.n8n_update_streaks(wf, ex, state, N8N_NOW, window_s)


def test_n8n_streak_advances_once_per_new_failure():
    wf = _workflows(("1", "Prod Flow", True))
    state = {}
    assert _run(wf, _errors(("e1", "1", 5)), state) == {"Prod Flow": 1}
    # same failure still newest (no new run) -> held at 1, not double-counted across cycles
    assert _run(wf, _errors(("e1", "1", 5)), state) == {"Prod Flow": 1}
    # a new failure -> streak 2
    assert _run(wf, _errors(("e2", "1", 1), ("e1", "1", 5)), state) == {"Prod Flow": 2}


def test_n8n_streak_resets_when_failure_ages_past_window():
    wf = _workflows(("1", "Prod Flow", True))
    state = {"1": {"last_id": "e1", "streak": 2}}
    # newest error is 3h old, window 2h -> recovered/idle -> reset, drops out
    assert _run(wf, _errors(("e1", "1", 180)), state) == {}
    assert state["1"]["streak"] == 0


def test_n8n_verdict_systemic_pages_before_consecutive():
    # two workflows each failing twice (< consecutive_max 3) -> systemic, one alert
    ok, msg = checks.service.n8n_verdict({"A Flow": 2, "B Flow": 2}, 3, 2, 2)
    assert not ok and "systemic" in msg and "2 workflows" in msg


def test_n8n_names_each_failing_workflow():
    single = CheckResult.of(checks.service.n8n_verdict({"A Flow": 3}, 3, 2, 2))
    systemic = CheckResult.of(
        checks.service.n8n_verdict({"A Flow": 2, "B Flow": 2}, 3, 2, 2)
    )
    assert single.details == ("A Flow",)
    assert systemic.details == ("A Flow", "B Flow")


def test_n8n_missing_stoppedat_falls_back_to_startedat():
    wf = _workflows(("1", "Prod Flow", True))
    ex = {
        "data": [
            {"id": "e1", "workflowId": "1", "status": "error", "startedAt": _n8n_ago(5)}
        ]
    }
    assert checks.service.n8n_update_streaks(wf, ex, {}, N8N_NOW, 7200) == {
        "Prod Flow": 1
    }


def test_n8n_check_down_after_consecutive_failures(seq, cfg, state):
    # a workflow pages only once its streak reaches N8N_CONSECUTIVE_MAX (3) distinct failures
    cfg = replace(cfg, N8N_API_KEY="x")
    wf = {"data": [{"id": "1", "name": "Prod Flow", "active": True}]}

    def cycle(eid):
        ex = {
            "data": [
                {"id": eid, "workflowId": "1", "status": "error", "stoppedAt": N8N_ISO}
            ]
        }
        return checks.service.check_n8n(
            cfg, FakeSources(state=state, get_json=seq(wf, ex)), now=N8N_NOW
        )

    assert cycle("e1")[0]  # streak 1 -> up
    assert cycle("e2")[0]  # streak 2 -> up
    ok, msg = cycle("e3")  # streak 3 -> down
    assert not ok
    assert "Prod Flow" in msg and "consecutive" in msg

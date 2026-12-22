"""Property tests for the restart time `probe.py health` reads off a container status."""

from datetime import timedelta

from hypothesis import example, given
from hypothesis import strategies as st

from _probe_health_fixtures import NOW
from diagnostics.probe_lib import health_rollout
from diagnostics.probe_lib.health_rollout import (
    RECENT_RESTART_SECONDS,
    Workload,
    parse_pods,
)

_WORKLOAD = Workload.from_item(
    {
        "status": {
            "updatedReplicas": 1,
            "readyReplicas": 1,
            "availableReplicas": 1,
        }
    }
)


def _ago(seconds):
    return (NOW - timedelta(seconds=seconds)).isoformat()


def _health(last_state, started_at, count=2):
    status = {
        "name": "app",
        "restartCount": count,
        "lastState": last_state,
        "state": {"running": {"startedAt": started_at}},
    }
    doc = {
        "items": [
            {"metadata": {"name": "svc-abc"}, "status": {"containerStatuses": [status]}}
        ]
    }
    return health_rollout.format_k8s_health(_WORKLOAD, parse_pods(doc), "svc", NOW)


@given(
    last_state=st.sampled_from([{}, {"waiting": {}}]),
    age=st.integers(min_value=0, max_value=10 * RECENT_RESTART_SECONDS),
    count=st.integers(min_value=1, max_value=50),
)
@example(last_state={"waiting": {}}, age=RECENT_RESTART_SECONDS - 1, count=2)
@example(last_state={"waiting": {}}, age=RECENT_RESTART_SECONDS, count=2)
def test_a_restart_with_no_exit_record_ages_from_the_running_start(
    last_state, age, count
):
    text, code = _health(last_state, _ago(age), count)
    if age < RECENT_RESTART_SECONDS:
        assert code == 1
        assert f"restarted {age}s ago" in text
    else:
        assert code == 0, text


@given(
    finished_at=st.text().map(lambda s: f"not-a-time {s}"),
    age=st.integers(min_value=RECENT_RESTART_SECONDS, max_value=10**6),
)
def test_an_unreadable_exit_time_is_not_replaced_by_the_running_start(finished_at, age):
    text, code = _health({"terminated": {"finishedAt": finished_at}}, _ago(age))
    assert code == 1
    assert "unreadable time" in text

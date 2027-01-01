from renderer.builders import workload

READY = {"httpGet": {"path": "/ready", "port": 80}}
LIVE = {"httpGet": {"path": "/live", "port": 80}}


def _handlers(checks: dict) -> list[dict]:
    names = ("startupProbe", "readinessProbe", "livenessProbe")
    return [{"httpGet": checks[name]["httpGet"]} for name in names]


def test_the_app_gets_the_whole_start_budget_before_a_restart():
    startup = workload.probes(READY, start_seconds=180)["startupProbe"]
    assert startup["periodSeconds"] * startup["failureThreshold"] == 180


def test_one_handler_serves_all_three_checks_unless_another_is_named():
    assert _handlers(workload.probes(READY)) == [READY, READY, READY]
    assert _handlers(workload.probes(READY, live=LIVE)) == [READY, READY, LIVE]
    assert _handlers(workload.probes(READY, live=LIVE, startup=LIVE)) == [
        LIVE,
        READY,
        LIVE,
    ]


def test_live_timing_changes_liveness_alone():
    default = workload.probes(READY)
    slow = workload.probes(READY, live_timing={"failureThreshold": 10})
    assert slow["livenessProbe"] == {**default["livenessProbe"], "failureThreshold": 10}
    assert slow["readinessProbe"] == default["readinessProbe"]

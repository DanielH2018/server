"""The deploy hold and master CI, as the gate reader answers them from its two sources."""

import json
from dataclasses import asdict

from deploy_ui_lib.deploy_ui_gates import MASTER_CI, GateReader, GreenRun
from deploy_ui_lib.deploy_ui_reads import Unavailable


def _series(name: str, value: str) -> dict:
    return {"metric": {"__name__": name}, "value": [0, value]}


HELD = json.dumps(
    {
        "data": {
            "result": [
                _series("homelab_deploy_hold_active", "1"),
                _series("homelab_deploy_hold_age_seconds", "7500"),
                _series("homelab_deploy_unpromoted_age_seconds", "60"),
                _series("homelab_deploy_read_timestamp_seconds", "1796323800"),
                _series(
                    "homelab_deploy_last_good_pushed_timestamp_seconds", "1796320000"
                ),
            ]
        }
    }
)
RED = json.dumps(
    [
        {
            "status": "completed",
            "conclusion": "failure",
            "headSha": "8bc8c855ceee",
            "url": "u",
        }
    ]
)


class Out:
    """`App._out` answering the two reads; `calls` lists each argv's first word."""

    def __init__(self, prom: str | None, runs: str) -> None:
        self.prom, self.runs, self.calls = prom, runs, []

    def __call__(self, argv, _timeout) -> str:
        self.calls.append(argv[0])
        if tuple(argv) == MASTER_CI:
            return self.runs
        if self.prom is None:
            raise Unavailable("curl: (7) no route")
        return self.prom


def test_one_read_answers_the_hold_from_prometheus_and_master_ci_from_gh_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    out = Out(HELD, RED)
    gates = GateReader(out, "https://prom")
    found = asdict(gates())
    assert found["hold"] == {
        "active": True,
        "age_s": 7500,
        "promoted_before": 1796323740.0,
        "last_good_pushed_at": 1796320000.0,
    }
    assert found["master_ci"] == {
        "state": "red",
        "tone": "bad",
        "sha": "8bc8c855",
        "url": "u",
        "green_runs": (),
    }
    assert asdict(gates()) == found and out.calls == ["curl", "gh"]


def test_a_failed_hold_read_is_named_and_leaves_master_ci_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    found = asdict(GateReader(Out(None, "[]"), "https://prom")())
    assert found["hold"] is None and "no route" in found["hold_unavailable"]
    assert found["master_ci"]["state"] == "pending"
    absent = GateReader(
        Out(json.dumps({"data": {"result": []}}), "[]"), "https://prom"
    )()
    assert "no homelab_deploy_hold_active series" in absent.hold_unavailable


def test_master_ci_carries_when_each_listed_run_that_passed_was_pushed_and_went_green_is_clean():
    def run(conclusion: str, pushed: str, done: str) -> dict:
        return {
            "status": "completed",
            "conclusion": conclusion,
            "headSha": "8bc8c855ceee",
            "url": "u",
            "createdAt": pushed,
            "updatedAt": done,
        }

    runs = json.dumps(
        [
            run("failure", "2026-12-03T19:20:00Z", "2026-12-03T19:30:00Z"),
            run("success", "2026-12-03T18:50:00Z", "2026-12-03T19:00:00Z"),
            run("cancelled", "2026-12-03T18:20:00Z", "2026-12-03T18:30:00Z"),
        ]
    )
    found = GateReader(Out(HELD, runs), "https://prom")()
    assert found.master_ci is not None
    assert (found.master_ci.state, found.master_ci.green_runs) == (
        "red",
        (GreenRun(1796323800.0, 1796324400.0),),
    )


def test_an_unpromoted_age_without_its_read_time_reads_as_no_reading_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Needs attention
    undated = json.dumps(
        {
            "data": {
                "result": [
                    _series("homelab_deploy_hold_active", "0"),
                    _series("homelab_deploy_unpromoted_age_seconds", "0"),
                ]
            }
        }
    )
    gates = GateReader(Out(undated, "[]"), "https://prom")()
    assert gates.hold is not None and gates.prod().promoted_before is None

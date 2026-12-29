"""The log-rule alerts the check exporter serves from `loki-homelab`'s ruler."""

import os

import pytest

import cli
import deploy_pipeline
import log_alerts
import verdict_export
from _bridge_env import bridge_env
from _fake_sources import FakeSources, mk
from bridge.types import Check


def _alert(name, state="firing", **labels):
    return {
        "labels": {"alertname": name, "service": "demo", "severity": "critical"}
        | labels,
        "annotations": {},
        "state": state,
        "value": "1e+00",
    }


def _ruler(*alerts):
    body = {"status": "success", "data": {"alerts": list(alerts)}}
    return FakeSources(prom_vector=lambda q: [], get_json=lambda url: body)


def _raise(_url):
    raise RuntimeError("connection refused")


def test_only_firing_alerts_are_read_and_a_rules_own_labels_collapse(cfg):
    src = _ruler(
        _alert("Demo", machine="daniel-box"),
        _alert("Demo", machine="daniel-server"),
        _alert("Waiting", state="pending"),
    )
    assert log_alerts.firing(cfg, src) == [
        {"alertname": "Demo", "service": "demo", "severity": "critical"}
    ]
    assert src.queries("get_json") == [cfg.LOKI_URL + "/prometheus/api/v1/alerts"]


@pytest.mark.parametrize(
    "answer",
    [_raise, lambda _url: {"status": "error"}, lambda _url: ["not", "an", "object"]],
    ids=["unreachable", "error-status", "wrong-shape"],
)
def test_a_failed_read_serves_no_alert_and_is_logged(cfg, capsys, answer):
    assert log_alerts.firing(cfg, FakeSources(get_json=answer)) == []
    assert "log-alerts: read failed" in capsys.readouterr().out


def test_the_loop_serves_each_cycles_firing_alerts_and_drops_a_cleared_one():
    class Stop(Exception):
        pass

    answers = [[_alert("Demo")], []]
    export = verdict_export.CheckExposition(300)
    served = []

    def sleep(_seconds):
        served.append(
            [
                line
                for line in export.body().decode().splitlines()
                if line.startswith("homelab_log_alert")
            ]
        )
        if not answers:
            raise Stop

    with pytest.raises(Stop):
        cli.main(
            [],
            env=bridge_env(HEARTBEAT_FILE=os.devnull),
            checks=[Check("noop", mk([], "noop"))],
            sources=FakeSources(
                prom_vector=lambda q: [],
                get_json=lambda url: {
                    "status": "success",
                    "data": {"alerts": answers.pop(0)},
                },
            ),
            sleep=sleep,
            exposition=deploy_pipeline.Exposition(),
            check_exposition=export,
        )
    assert served == [
        [
            'homelab_log_alert{alertstate="firing",alertname="Demo",service="demo",'
            'severity="critical"} 1'
        ],
        [],
    ]

#!/usr/bin/env python3
"""`set_device_option.sh` against a fixture login file and stubbed mosquitto clients.

The script is shell, so the suite can only see it by running it. `mosquitto_pub` and
`mosquitto_sub` are stubs on PATH: the pub stub records the topic and payload it was
handed, the sub stub answers with whatever state a test puts in `Z2M_STUB_STATE`. Nothing
reaches a broker.

Run: uv run pytest scripts/z2m/tests/test_set_device_option.py
"""

import json
import os
import subprocess

import pytest

from pathlib import Path
from lib.proc_testing import fake_bin, path_with
from lib.repo_paths import REPO as _REPO

_SCRIPT = _REPO / "scripts" / "z2m" / "set_device_option.sh"

_LOGIN = json.dumps({"username": "agent-user", "password": "agent-pass"})

# Records every argument on one line so a test can assert the topic and payload exactly.
_MOSQUITTO_PUB = """#!/bin/bash
printf '%s\\n' "$@" >"$Z2M_STUB_PUB_ARGS"
"""

# Answers the canned state after a short delay (the republish arriving after the publish); an empty
# Z2M_STUB_STATE is a device that never answers.
_MOSQUITTO_SUB = """#!/bin/bash
printf '%s\\n' "$@" >"$Z2M_STUB_SUB_ARGS"
sleep 1
[[ -n "$Z2M_STUB_STATE" ]] && printf '%s\\n' "$Z2M_STUB_STATE"
exit 0
"""


# Answers the one read the script makes, and nothing for a cluster without the Service.
_KUBECTL = """#!/bin/bash
[[ "$*" == "-n homelab get service mosquitto -o jsonpath={.spec.clusterIP}" ]] || exit 2
[[ -n "$Z2M_STUB_CLUSTER_IP" ]] || exit 1
printf '%s' "$Z2M_STUB_CLUSTER_IP"
"""


def _run(
    tmp_path: Path,
    args: list[str],
    state: str,
    *,
    login: str | None = _LOGIN,
    host: str = "broker.test",
    cluster_ip: str = "",
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    login_file = tmp_path / "mqtt-agent.json"
    if login is not None:
        login_file.write_text(login)
    bin_dir = fake_bin(
        tmp_path / "bin",
        mosquitto_pub=_MOSQUITTO_PUB,
        mosquitto_sub=_MOSQUITTO_SUB,
        kubectl=_KUBECTL,
    )
    pub_args = tmp_path / "pub-args"
    sub_args = tmp_path / "sub-args"
    env = dict(
        os.environ,
        PATH=path_with(bin_dir),
        Z2M_MQTT_HOST=host,
        Z2M_STUB_CLUSTER_IP=cluster_ip,
        Z2M_MQTT_LOGIN=str(login_file),
        Z2M_READBACK_TIMEOUT="3",
        Z2M_STUB_STATE=state,
        Z2M_STUB_PUB_ARGS=str(pub_args),
        Z2M_STUB_SUB_ARGS=str(sub_args),
    )
    result = subprocess.run(
        [str(_SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    recorded = pub_args.read_text().splitlines() if pub_args.exists() else []
    subscribed = sub_args.read_text().splitlines() if sub_args.exists() else []
    if subscribed:
        recorded += ["--subscribed", *subscribed]
    return result, recorded


def _payload(recorded: list[str]) -> dict:
    return json.loads(recorded[recorded.index("-m") + 1])


def _topics(recorded: list[str]) -> tuple[str, str]:
    """The published topic and the subscribed topic."""
    split = recorded.index("--subscribed")
    published, subscribed = recorded[:split], recorded[split + 1 :]
    return (
        published[published.index("-t") + 1],
        subscribed[subscribed.index("-t") + 1],
    )


def test_a_matching_readback_is_confirmed_and_a_number_is_sent_unquoted(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    result, recorded = _run(
        tmp_path,
        ["Aqara FP300", "absence_delay_timer", "60"],
        state=json.dumps({"absence_delay_timer": 60, "presence": True}),
    )
    assert result.returncode == 0, result.stderr
    assert recorded[recorded.index("-t") + 1] == "zigbee2mqtt/Aqara FP300/set"
    assert _payload(recorded) == {"absence_delay_timer": 60}


def test_a_bare_word_is_sent_as_a_json_string(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    result, recorded = _run(
        tmp_path,
        ["Aqara FP300", "motion_sensitivity", "high"],
        state=json.dumps({"motion_sensitivity": "high"}),
    )
    assert result.returncode == 0, result.stderr
    assert _payload(recorded) == {"motion_sensitivity": "high"}


def test_a_different_readback_is_flagged(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    result, _recorded = _run(
        tmp_path,
        ["Aqara FP300", "motion_sensitivity", "high"],
        state=json.dumps({"motion_sensitivity": "medium"}),
    )
    assert result.returncode == 1, result.stderr
    assert 'republished motion_sensitivity = "medium"' in result.stderr


@pytest.mark.parametrize("value", [False, None])
def test_false_and_null_are_sent_as_json_and_not_as_words(tmp_path, value):
    result, recorded = _run(
        tmp_path,
        ["Aqara FP300", "led_disabled_night", json.dumps(value)],
        state=json.dumps({"led_disabled_night": value}),
    )
    assert result.returncode == 0, result.stderr
    assert _payload(recorded) == {"led_disabled_night": value}


@pytest.mark.parametrize("earlier", [{"pm25": 4}, {"fan_speed": 1}])
def test_a_message_from_before_the_change_does_not_decide(tmp_path, earlier):
    result, _recorded = _run(
        tmp_path,
        ["Air Purifier", "fan_speed", "3"],
        state=f"{json.dumps(earlier)}\n{json.dumps({'fan_speed': 3})}",
    )
    assert result.returncode == 0, result.stderr


def test_a_message_that_does_not_name_the_key_is_unconfirmed(tmp_path):
    result, _recorded = _run(
        tmp_path, ["Air Purifier", "fan_speed", "3"], state=json.dumps({"pm25": 4})
    )
    assert result.returncode == 2, result.stderr


def test_no_readback_is_unconfirmed_not_rejected(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    result, recorded = _run(
        tmp_path, ["Aqara FP300", "motion_sensitivity", "high"], state=""
    )
    assert result.returncode == 2, result.stderr
    assert "unconfirmed" in result.stderr
    # The publish still happened: a silent device is not a reason to skip the set.
    assert _payload(recorded) == {"motion_sensitivity": "high"}


@pytest.mark.parametrize("args", [[], ["Aqara FP300"], ["Aqara FP300", "k"]])
def test_fewer_than_three_arguments_is_a_usage_error(tmp_path, args):
    result, recorded = _run(tmp_path, args, state="")
    assert result.returncode == 64
    assert recorded == []


def test_the_scoped_login_from_the_login_file_reaches_both_clients(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#Who runs it
    result, recorded = _run(
        tmp_path,
        ["Aqara FP300", "motion_sensitivity", "high"],
        state=json.dumps({"motion_sensitivity": "high"}),
    )
    assert result.returncode == 0, result.stderr
    split = recorded.index("--subscribed")
    for client in (recorded[:split], recorded[split + 1 :]):
        assert client[client.index("-u") + 1] == "agent-user"
        assert client[client.index("-P") + 1] == "agent-pass"


def test_an_unreadable_login_is_a_usage_error_and_publishes_nothing(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#Who runs it
    result, recorded = _run(
        tmp_path, ["Aqara FP300", "motion_sensitivity", "high"], state="", login=None
    )
    assert result.returncode == 64
    assert "cannot read the broker login" in result.stderr
    assert recorded == []


def test_options_mode_sets_a_device_option_through_the_bridge(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    reply = {
        "data": {
            "id": "Tap Dial",
            "from": {},
            "to": {"availability": {"timeout": 150}},
        },
        "status": "ok",
    }
    result, recorded = _run(
        tmp_path,
        ["--options", "Tap Dial", "availability", '{"timeout":150}'],
        state=json.dumps(reply),
    )
    assert result.returncode == 0, result.stderr
    assert _topics(recorded) == (
        "zigbee2mqtt/bridge/request/device/options",
        "zigbee2mqtt/bridge/response/device/options",
    )
    assert _payload(recorded) == {
        "id": "Tap Dial",
        "options": {"availability": {"timeout": 150}},
    }


def test_options_mode_reports_the_bridge_error(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    reply = {"data": {}, "status": "error", "error": "Device 'Tap Dail' does not exist"}
    result, _recorded = _run(
        tmp_path,
        ["--options", "Tap Dail", "availability", '{"timeout":150}'],
        state=json.dumps(reply),
    )
    assert result.returncode == 1, result.stderr
    assert "does not exist" in result.stderr


_REPORTING = {
    "endpoint": 1,
    "minimum_report_interval": 60,
    "maximum_report_interval": 3600,
    "reportable_change": 10,
}


def test_reporting_mode_configures_an_attribute_through_the_bridge(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    reply = {
        "data": {
            "id": "Desk Surge Protector Strip",
            "cluster": "haElectricalMeasurement",
            "attribute": "activePower",
            **_REPORTING,
        },
        "status": "ok",
    }
    result, recorded = _run(
        tmp_path,
        [
            "--reporting",
            "Desk Surge Protector Strip",
            "haElectricalMeasurement.activePower",
            json.dumps(_REPORTING),
        ],
        state=json.dumps(reply),
    )
    assert result.returncode == 0, result.stderr
    assert _topics(recorded) == (
        "zigbee2mqtt/bridge/request/device/reporting/configure",
        "zigbee2mqtt/bridge/response/device/reporting/configure",
    )
    assert _payload(recorded) == {
        "id": "Desk Surge Protector Strip",
        "cluster": "haElectricalMeasurement",
        "attribute": "activePower",
        **_REPORTING,
    }


def test_reporting_mode_reports_the_bridge_error(tmp_path):
    # fact: .claude/skills/z2m-device-setting/SKILL.md#2. Apply and confirm
    reply = {
        "data": {},
        "status": "error",
        "error": "ZCL command 0x282c02bfffe8f2a1/1 haElectricalMeasurement.configureReporting failed (Timeout)",
    }
    result, _recorded = _run(
        tmp_path,
        [
            "--reporting",
            "Desk Surge Protector Strip",
            "haElectricalMeasurement.activePower",
            json.dumps(_REPORTING),
        ],
        state=json.dumps(reply),
    )
    assert result.returncode == 1, result.stderr
    assert "configureReporting failed (Timeout)" in result.stderr


def test_without_a_host_both_clients_dial_the_service_address(tmp_path):
    # fact: k8s/roles/mosquitto/CLAUDE.md#mosquitto — the MQTT broker for zigbee2mqtt and Home Assistant
    result, recorded = _run(
        tmp_path,
        ["Aqara FP300", "absence_delay_timer", "60"],
        state=json.dumps({"absence_delay_timer": 60}),
        host="",
        cluster_ip="192.0.2.7",
    )
    assert result.returncode == 0, result.stderr
    hosts = [recorded[i + 1] for i, arg in enumerate(recorded) if arg == "-h"]
    assert hosts == ["192.0.2.7", "192.0.2.7"]


def test_no_service_address_is_a_usage_error_and_publishes_nothing(tmp_path):
    result, recorded = _run(
        tmp_path, ["Aqara FP300", "absence_delay_timer", "60"], state="", host=""
    )
    assert result.returncode == 64
    assert "no broker address" in result.stderr
    assert recorded == []

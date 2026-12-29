"""Hermetic tests for the HA state-model extractor + checks (no live HA / Docker / network)."""

from home_assistant import ha_state_model as hsm
from diagnostics.probe_lib import ha
from lib import yaml_fast
from lib.json_types import as_object


def test_call_service_handles_service_and_action_keys():
    assert hsm.call_service({"service": "light.turn_on"}) == "light.turn_on"
    assert hsm.call_service({"action": "fan.set_percentage"}) == "fan.set_percentage"
    assert hsm.call_service({"condition": "state"}) is None


def test_call_targets_scalar_list_and_legacy_forms():
    assert hsm.call_targets({"service": "x.y", "target": {"entity_id": "light.a"}}) == [
        "light.a"
    ]
    assert hsm.call_targets(
        {"service": "x.y", "target": {"entity_id": ["light.a", "light.b"]}}
    ) == ["light.a", "light.b"]
    # legacy top-level + data.entity_id forms
    assert hsm.call_targets({"service": "x.y", "entity_id": "switch.a"}) == ["switch.a"]
    assert hsm.call_targets({"service": "x.y", "data": {"entity_id": "scene.a"}}) == [
        "scene.a"
    ]


def test_iter_service_calls_recurses_choose_if_repeat():
    action = [
        {
            "choose": [
                {
                    "conditions": [{"condition": "state"}],
                    "sequence": [
                        {
                            "service": "input_boolean.turn_on",
                            "target": {"entity_id": "input_boolean.x"},
                        }
                    ],
                }
            ],
            "default": [
                {
                    "if": [{"condition": "state"}],
                    "then": [
                        {"service": "timer.start", "target": {"entity_id": "timer.t"}}
                    ],
                    "else": [
                        {
                            "repeat": {
                                "sequence": [
                                    {
                                        "service": "light.turn_off",
                                        "target": {"entity_id": "light.l"},
                                    }
                                ]
                            }
                        }
                    ],
                }
            ],
        },
    ]
    svcs = {hsm.call_service(c) for c in hsm.iter_service_calls(action)}
    assert svcs == {"input_boolean.turn_on", "timer.start", "light.turn_off"}


SCENES = [
    {
        "id": "bedroom_nightlight",
        "name": "Bedroom Nightlight",
        "entities": {"light.bedroom_lights": {"state": "on"}},
    },
]


def test_extract_writes_attributes_and_resolves_scenes():
    autos = [
        {
            "id": "a",
            "alias": "Bedroom away",
            "action": [
                {
                    "service": "light.turn_off",
                    "target": {"entity_id": "light.bedroom_lights"},
                },
                {
                    "service": "scene.turn_on",
                    "target": {"entity_id": "scene.bedroom_nightlight"},
                },
            ],
        },
    ]
    scripts = {
        "bedroom_bedtime": {
            "sequence": [
                {
                    "service": "input_boolean.turn_on",
                    "target": {"entity_id": "input_boolean.bedroom_sleep_mode"},
                },
                {
                    "service": "light.turn_on",
                    "target": {"entity_id": "light.bedroom_lights"},
                },
                {"service": "light.turn_on", "target": {"entity_id": "{{ some_var }}"}},
            ]
        },
    }
    writes, dynamic = hsm.extract_writes(autos, scripts, hsm.scene_entity_map(SCENES))
    # scene.turn_on resolved to the light; direct light.turn_off also attributed
    assert writes["light.bedroom_lights"] == [
        "automation.bedroom_away",
        "script.bedroom_bedtime",
    ]
    assert writes["input_boolean.bedroom_sleep_mode"] == ["script.bedroom_bedtime"]
    assert dynamic["script.bedroom_bedtime"] == ["{{ some_var }}"]
    # the scene entity itself is not recorded as a written entity
    assert "scene.bedroom_nightlight" not in writes


def test_extract_writes_resolves_the_trigger_entity_and_its_light_group():
    autos = [
        {
            "alias": "Rejoin",
            "trigger": [{"platform": "state", "entity_id": ["light.a", "light.b"]}],
            "action": [
                {
                    "service": "light.turn_off",
                    "target": {"entity_id": "{{ trigger.entity_id }}"},
                }
            ],
        }
    ]
    config = {
        "light": [
            {"platform": "group", "name": "Bedroom Lights", "entities": ["light.a"]}
        ]
    }
    writes, dynamic = hsm.extract_writes(autos, {}, {}, hsm.light_group_members(config))
    assert writes == {
        "light.a": ["automation.rejoin"],
        "light.b": ["automation.rejoin"],
        "light.bedroom_lights": ["automation.rejoin"],
    }
    assert dynamic == {}


def test_a_target_built_from_a_group_s_member_list_is_a_write_to_the_group():
    lit = "{{ expand(state_attr('light.bedroom_lights', 'entity_id')) | list }}"
    autos = [
        {
            "alias": "Retry",
            "action": [{"service": "light.turn_off", "target": {"entity_id": lit}}],
        }
    ]
    group_of = {"light.a": "light.bedroom_lights", "light.b": "light.bedroom_lights"}
    writes, dynamic = hsm.extract_writes(autos, {}, {}, group_of)
    assert writes == {"light.bedroom_lights": ["automation.retry"]}
    assert dynamic == {}


def test_cmd_refresh_writes_both_snapshots(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(hsm, "STATE_DIR", tmp_path)
    monkeypatch.setattr(hsm, "EXTERNAL_YAML", tmp_path / "external_entities.yml")
    monkeypatch.setattr(
        hsm, "EXTERNAL_SERVICES_YAML", tmp_path / "external_services.yml"
    )
    (tmp_path / "external_entities.yml").write_text(
        "entities:\n  - sensor.outdoor_pm2_5\n  - timer.removed\n"
    )
    rc = hsm.cmd_refresh(
        get_states=lambda: [
            {"entity_id": "sensor.outdoor_pm2_5", "attributes": {}},
            {"entity_id": "timer.removed", "attributes": {"restored": True}},
        ],
        get_services=lambda: {"notify.mobile_app_pixel_watch_3", "light.turn_on"},
    )
    assert rc == 0
    saved: dict = as_object(
        yaml_fast.safe_load((tmp_path / "external_services.yml").read_text()),
        "external_services.yml",
    )
    assert "notify.mobile_app_pixel_watch_3" in saved["services"]
    entities = (tmp_path / "external_entities.yml").read_text()
    assert ha.snapshot_entity_ids(entities) == {"sensor.outdoor_pm2_5"}
    assert "  timer.removed" in capsys.readouterr().out.splitlines()


def test_state_md_lists_the_writers_of_a_target_that_is_no_actuator():
    model = {
        "cells": {},
        "actuators": ["light.a"],
        "writes": {"input_boolean.b": ["automation.x"], "light.a": ["script.y"]},
        "dynamic_writes": {},
    }

    actuators, others = hsm.render_state_md(model).split("## Other write targets")

    assert "- **`light.a`** ← `script.y`" in actuators
    assert "- **`input_boolean.b`** ← `automation.x`" in others
    assert "light.a" not in others

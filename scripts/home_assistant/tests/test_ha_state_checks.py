"""Hermetic tests for the HA state-model checks (no live HA / Docker / network)."""

from home_assistant import ha_state_checks as hsm


def test_override_writer_errors_flags_undeclared_writer():
    # fact: k8s/roles/home-assistant/CLAUDE.md#Never hand-edit the derived state model; `probe.py ha verify-automations` is the post-deploy gate
    # fact: .claude/skills/ha-edit-automation/SKILL.md#3b. Regenerate the state model if you changed who writes what
    # fact: .claude/agents/home-assistant-engineer.md#Method
    writes = {
        "input_boolean.bedroom_sleep_mode": [
            "script.bedroom_bedtime",
            "automation.new_thing",
        ]
    }
    expected = {"input_boolean.bedroom_sleep_mode": ["script.bedroom_bedtime"]}
    errs = hsm.override_writer_errors(writes, expected)
    assert any("automation.new_thing" in e for e in errs)


def test_override_writer_errors_clean_when_match():
    writes = {"input_boolean.bedroom_sleep_mode": ["script.bedroom_bedtime"]}
    expected = {"input_boolean.bedroom_sleep_mode": ["script.bedroom_bedtime"]}
    assert hsm.override_writer_errors(writes, expected) == []


_HELD = ("bedroom_co2_high_held", "bedroom_nox_high_held", "bedroom_voc_high_held")


def _threshold_config(declared, triggers, cfg=None, held=_HELD):
    action = [{"variables": {"cfg": cfg}}] if cfg is not None else []
    return {
        "binary_sensor": declared,
        "template": [{"binary_sensor": [{"unique_id": uid} for uid in held]}],
        "script": {},
        "automation": [
            {
                "id": "bedroom_threshold_alert",
                "alias": "Bedroom threshold alert",
                "trigger": triggers,
                "action": action,
            }
        ],
    }


_CO2 = {
    "platform": "threshold",
    "name": "Bedroom CO2 high",
    "entity_id": "sensor.x",
    "upper": 1,
}
_NOX = {
    "platform": "threshold",
    "name": "Bedroom NOx high",
    "entity_id": "sensor.z",
    "upper": 1,
}
_VOC = {
    "platform": "threshold",
    "name": "Bedroom VOC high",
    "entity_id": "sensor.y",
    "upper": 1,
}
_AQ_PAIR = [
    {
        "platform": "state",
        "entity_id": ["binary_sensor.bedroom_co2_high_held"],
        "to": "on",
        "id": "airquality_bad",
    },
    {
        "platform": "state",
        "entity_id": ["binary_sensor.bedroom_co2_high_held"],
        "to": "off",
        "id": "airquality_ok",
    },
]


def test_threshold_pairing_clean_when_wired_both_directions():
    assert hsm.threshold_pairing_errors(_threshold_config([_CO2], _AQ_PAIR)) == []


def test_threshold_pairing_flags_declared_but_unwired_sensor():
    # NOx declared but not added to any trigger list -> flagged (the half-added-metric case).
    errs = hsm.threshold_pairing_errors(_threshold_config([_CO2, _NOX], _AQ_PAIR))
    assert any("bedroom_nox_high" in e for e in errs)


def test_threshold_pairing_accepts_moderate_voc_without_an_alert():
    assert hsm.threshold_pairing_errors(_threshold_config([_CO2, _VOC], _AQ_PAIR)) == []


def test_threshold_pairing_flags_a_threshold_with_no_held_sensor():
    errs = hsm.threshold_pairing_errors(_threshold_config([_CO2], _AQ_PAIR, held=()))
    assert errs == [
        "threshold binary_sensor.bedroom_co2_high has no "
        "binary_sensor.bedroom_co2_high_held template sensor"
    ]


def test_threshold_pairing_flags_a_trigger_on_the_raw_threshold():
    triggers = [
        {**t, "entity_id": ["binary_sensor.bedroom_co2_high"]} for t in _AQ_PAIR
    ]
    errs = hsm.threshold_pairing_errors(_threshold_config([_CO2], triggers))
    assert any("bedroom_co2_high is not the held sensor" in e for e in errs)


def test_threshold_pairing_flags_missing_ok_category():
    # A category with a _bad trigger but no _ok (the half-added-category case).
    triggers = [
        {
            "platform": "state",
            "entity_id": ["binary_sensor.bedroom_co2_high_held"],
            "to": "on",
            "id": "airquality_bad",
        }
    ]
    errs = hsm.threshold_pairing_errors(_threshold_config([_CO2], triggers))
    assert any("missing its _ok" in e for e in errs)


def test_threshold_pairing_flags_one_direction_only():
    # CO2 wired in the _bad (on) list but absent from the _ok (off) list -> direction gap.
    triggers = [
        {
            "platform": "state",
            "entity_id": ["binary_sensor.bedroom_co2_high_held"],
            "to": "on",
            "id": "airquality_bad",
        },
        {"platform": "state", "entity_id": [], "to": "off", "id": "airquality_ok"},
    ]
    errs = hsm.threshold_pairing_errors(_threshold_config([_CO2], triggers))
    assert any("off trigger direction" in e for e in errs)


# cfg-coverage: a category wired into triggers but missing from the inline Jinja `cfg` routing map
# KeyErrors at runtime on its first crossing (the pairing check alone can't see it). Literal
# key-presence check only — the cfg map is never parsed as a dict.
_BATTERY_PAIR = [
    {
        "platform": "state",
        "entity_id": ["binary_sensor.bedroom_tap_dial_battery_low_held"],
        "to": "on",
        "id": "battery_bad",
    },
    {
        "platform": "state",
        "entity_id": ["binary_sensor.bedroom_tap_dial_battery_low_held"],
        "to": "off",
        "id": "battery_ok",
    },
]


def test_threshold_cfg_coverage_flags_category_missing_from_cfg():
    cfg = "{{ {'airquality': {'bad': 'x', 'ok': 'y'}}[category] }}"  # has airquality, NOT battery
    config = _threshold_config([_CO2], _AQ_PAIR + _BATTERY_PAIR, cfg=cfg)
    errs = hsm.threshold_cfg_coverage_errors(config)
    assert any("battery" in e for e in errs)
    assert not any(
        "'airquality'" in e for e in errs
    )  # airquality IS in cfg -> not flagged


def test_threshold_cfg_coverage_clean_when_all_present():
    cfg = "{{ {'airquality': {'bad': 'x'}, 'battery': {'bad': 'z'}}[category] }}"
    assert (
        hsm.threshold_cfg_coverage_errors(
            _threshold_config([_CO2], _AQ_PAIR + _BATTERY_PAIR, cfg=cfg)
        )
        == []
    )


def test_threshold_cfg_coverage_skips_when_no_cfg():
    # action: [] (no cfg block) -> can't check, must not false-flag (keeps existing tests valid).
    assert hsm.threshold_cfg_coverage_errors(_threshold_config([_CO2], _AQ_PAIR)) == []


def test_threshold_cfg_coverage_no_prefix_false_match():
    # The non-brittleness guarantee: 'airquality' present must NOT satisfy 'airqualitysevere'.
    cfg = "{{ {'airquality': {'bad': 'x'}}[category] }}"
    severe = [
        {
            "platform": "state",
            "entity_id": ["binary_sensor.s"],
            "to": "on",
            "id": "airqualitysevere_bad",
        },
        {
            "platform": "state",
            "entity_id": ["binary_sensor.s"],
            "to": "off",
            "id": "airqualitysevere_ok",
        },
    ]
    errs = hsm.threshold_cfg_coverage_errors(
        _threshold_config([_CO2], _AQ_PAIR + severe, cfg=cfg)
    )
    assert any("airqualitysevere" in e for e in errs)


def test_alias_collision_flags_duplicate_slug():
    config = {
        "automation": [
            {"id": "a", "alias": "Bedroom away"},
            {"id": "b", "alias": "Bedroom  away"},
        ],
        "script": {},
    }
    assert hsm.alias_collision_errors(config) != []


def test_single_writer_errors_flags_unsanctioned_writer():
    # fact: .claude/skills/ha-edit-automation/SKILL.md#3b. Regenerate the state model if you changed who writes what
    # fact: .claude/agents/home-assistant-engineer.md#Method
    writes = {
        "light.bedroom_lights": ["script.bedroom_lights_set", "automation.sneaky_new"]
    }
    sanctioned = {
        "light.bedroom_lights": {
            "module": ["script.bedroom_lights_set"],
            "exemptions": [],
        }
    }
    errs = hsm.single_writer_errors(writes, sanctioned)
    assert any("sneaky_new" in e for e in errs)


def test_single_writer_errors_clean_when_all_sanctioned():
    writes = {
        "light.bedroom_lights": ["script.bedroom_lights_set", "script.bedroom_blip"]
    }
    sanctioned = {
        "light.bedroom_lights": {
            "module": ["script.bedroom_lights_set"],
            "exemptions": ["script.bedroom_blip"],
        }
    }
    assert hsm.single_writer_errors(writes, sanctioned) == []


def test_single_writer_flags_stale_sanctioned_entry():
    writes = {"light.x": ["script.live_writer"]}
    sanctioned = {
        "light.x": {
            "module": ["script.live_writer"],
            "exemptions": ["script.dead_writer"],
        }
    }
    errs = hsm.single_writer_errors(writes, sanctioned)
    assert errs == [
        "light.x: sanctioned writer script.dead_writer no longer writes it — "
        "remove it from state/sanctioned_writers.yml"
    ]


def test_single_writer_clean_when_derived_equals_allowed():
    writes = {"light.x": ["script.a", "script.b"]}
    sanctioned = {"light.x": {"module": ["script.a"], "exemptions": ["script.b"]}}
    assert hsm.single_writer_errors(writes, sanctioned) == []


def test_single_writer_still_flags_unsanctioned_writer():
    writes = {"light.x": ["script.a", "script.rogue"]}
    sanctioned = {"light.x": {"module": ["script.a"], "exemptions": []}}
    errs = hsm.single_writer_errors(writes, sanctioned)
    assert len(errs) == 1 and "unsanctioned writer script.rogue" in errs[0]


def test_freshness_errors_flag_stale_committed_file(tmp_path, monkeypatch):
    # fact: k8s/roles/home-assistant/CLAUDE.md#Never hand-edit the derived state model; `probe.py ha verify-automations` is the post-deploy gate
    # point the artifact paths at a temp dir with deliberately-wrong content
    # fact: .claude/skills/ha-edit-automation/SKILL.md#3b. Regenerate the state model if you changed who writes what
    monkeypatch.setattr(hsm, "DERIVED_YAML", tmp_path / "derived_state.yml")
    monkeypatch.setattr(hsm, "STATE_MD", tmp_path / "STATE.md")
    (tmp_path / "derived_state.yml").write_text("stale: true\n")
    (tmp_path / "STATE.md").write_text("stale\n")
    errs = hsm.freshness_errors()
    assert any("derived_state.yml" in e for e in errs)


def test_check_errors_on_real_role_is_clean_after_generate(tmp_path):
    # After Task 4/5/6 produced fresh artifacts + snapshot, the real role must validate clean.
    errs = hsm.check_errors()
    assert errs == [], "real role failed state-model checks:\n" + "\n".join(errs)


def _lights_set_call(extra):
    # `extra` is merged into the service-call dict, e.g. {"data": {"reason": "presence"}}
    return {
        "automation": [
            {
                "id": "a",
                "alias": "A",
                "action": [{"service": "script.bedroom_lights_set", **extra}],
            }
        ],
        "script": {},
    }


def test_mediator_reason_valid_passes():
    assert (
        hsm.mediator_reason_errors(_lights_set_call({"data": {"reason": "presence"}}))
        == []
    )


def test_mediator_reason_out_of_vocab_fails():
    errs = hsm.mediator_reason_errors(_lights_set_call({"data": {"reason": "naturl"}}))
    assert any("naturl" in e for e in errs)


def test_mediator_reason_missing_data_block_fails():
    errs = hsm.mediator_reason_errors(_lights_set_call({}))
    assert any("script.bedroom_lights_set" in e for e in errs)


def test_mediator_reason_yaml_bool_off_fails():
    # unquoted `off` in YAML 1.1 loads as Python False -> caught as not-a-string.
    errs = hsm.mediator_reason_errors(_lights_set_call({"data": {"reason": False}}))
    assert any("invalid reason" in e for e in errs)


def test_mediator_reason_fan_quoted_off_passes():
    config = {
        "automation": [],
        "script": {
            "s": {
                "sequence": [
                    {"service": "script.bedroom_fan_set", "data": {"reason": "off"}}
                ]
            }
        },
    }
    assert hsm.mediator_reason_errors(config) == []


def test_system_log_fire_event_required_when_triggered_and_missing():
    config = {
        "automation": [
            {
                "id": "ha_runtime_error_alert",
                "trigger": [{"platform": "event", "event_type": "system_log_event"}],
            }
        ]
    }
    errs = hsm.system_log_fire_event_errors(config)
    assert len(errs) == 1
    assert "ha_runtime_error_alert" in errs[0] and "fire_event" in errs[0]


def test_system_log_fire_event_clean_when_enabled():
    config = {
        "system_log": {"fire_event": True},
        "automation": [
            {
                "id": "a",
                "trigger": [{"platform": "event", "event_type": "system_log_event"}],
            }
        ],
    }
    assert hsm.system_log_fire_event_errors(config) == []


def test_system_log_fire_event_flags_when_false():
    config = {
        "system_log": {"fire_event": False},
        "automation": [{"id": "a", "trigger": [{"event_type": "system_log_event"}]}],
    }
    assert len(hsm.system_log_fire_event_errors(config)) == 1


def test_system_log_fire_event_clean_without_trigger():
    config = {
        "automation": [
            {"id": "a", "trigger": [{"platform": "state", "entity_id": "x"}]}
        ]
    }
    assert hsm.system_log_fire_event_errors(config) == []


def test_system_log_fire_event_handles_list_event_type():
    config = {
        "system_log": {"fire_event": True},
        "automation": [
            {"id": "a", "trigger": [{"event_type": ["other", "system_log_event"]}]}
        ],
    }
    assert hsm.system_log_fire_event_errors(config) == []

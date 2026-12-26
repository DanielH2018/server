"""`probe.py ha ...`: live Home Assistant state, and the alias-slug-vs-id trap.

An automation's alias slug is not its id, and looking one up by the other returns nothing rather
than erroring — which reads as "the automation did not fire". `match_automation` is what closes
that, and the WebSocket codec and trace parser are what `ha why` / `ha trace` are built on.
"""

import argparse
import json
import os
import subprocess

import pytest

from diagnostics.probe_lib import core
from lib import observability
from diagnostics.probe_lib import ha, ha_ws
from lib.json_types import JsonObject, as_object


def _auto(
    entity_id, _id, friendly, state="on", last_triggered="2026-06-20T12:00:00+00:00"
):
    return {
        "entity_id": entity_id,
        "state": state,
        "attributes": {
            "id": _id,
            "friendly_name": friendly,
            "last_triggered": last_triggered,
        },
    }


_HA_STATES: list[JsonObject] = [
    {"entity_id": "fan.tower_fan", "state": "on", "attributes": {}},
    _auto("automation.bedroom_presence_on", "presence_1", "Bedroom Presence On"),
    # alias-slug != id: the id is bedroom_fan_temperature, the entity_id is ..._control.
    _auto(
        "automation.bedroom_fan_temperature_control",
        "bedroom_fan_temperature",
        "Bedroom Fan Temperature Control",
    ),
]


def test_match_automation_by_entity_slug():
    m = ha.match_automation(_HA_STATES, "bedroom_presence_on")
    assert m is not None
    assert m["entity_id"] == "automation.bedroom_presence_on"


def test_match_automation_by_id_when_alias_differs():
    # Querying the id finds the entity even though its slug differs — the whole point.
    # fact: .claude/skills/ha-edit-automation/SKILL.md#The live API
    # fact: .claude/skills/ha-edit-automation/SKILL.md#The verification traps
    m = ha.match_automation(_HA_STATES, "bedroom_fan_temperature")
    assert m is not None
    assert m["entity_id"] == "automation.bedroom_fan_temperature_control"


def test_match_automation_by_friendly_name_slug():
    m = ha.match_automation(_HA_STATES, "bedroom_fan_temperature_control")
    assert m is not None
    assert as_object(m["attributes"], "attributes")["id"] == "bedroom_fan_temperature"


def test_match_automation_accepts_full_entity_id():
    m = ha.match_automation(_HA_STATES, "automation.bedroom_presence_on")
    assert m is not None
    assert as_object(m["attributes"], "attributes")["id"] == "presence_1"


def test_match_automation_none_for_unknown():
    assert ha.match_automation(_HA_STATES, "does_not_exist") is None


def test_ha_curl_argv_carries_no_token():
    # Regression guard: no element of argv may carry the bearer token (ps/history).
    argv = core.ha_curl_argv("http://h:8123/api/states/x")
    assert not any("Bearer" in a or "Authorization" in a for a in argv)


def test_ws_read_frame_decodes_extended_length():
    payload = b"y" * 300
    raw = bytes([0x81, 126]) + (300).to_bytes(2, "big") + payload
    pos = [0]

    def recv_exact(n):
        chunk = raw[pos[0] : pos[0] + n]
        pos[0] += n
        return chunk

    assert ha_ws.read_frame(recv_exact) == "y" * 300


_TRACE_BLOCKED: JsonObject = {
    "trigger": "state of binary_sensor.aqara_fp300_presence",
    "trace": {
        "trigger/0": [{"path": "trigger/0", "result": {}}],
        "condition/0": [{"path": "condition/0", "result": {"result": False}}],
    },
    "error": None,
}


def test_format_trace_marks_failed_condition():
    out = ha.format_trace(_TRACE_BLOCKED)
    assert "binary_sensor.aqara_fp300_presence" in out
    assert "condition/0" in out
    assert "FAIL" in out


def test_format_trace_reports_error():
    out = ha.format_trace({"trigger": {}, "trace": {}, "error": "boom"})
    assert "boom" in out


def test_expected_automation_ids_matches_top_level_only():
    from diagnostics.probe_lib.ha import expected_automation_ids

    text = (
        "- id: bedroom_presence_on\n"
        "  alias: Presence on\n"
        "  trigger:\n"
        "    - id: co2_bad\n"  # indented trigger id must NOT be captured
        "      platform: state\n"
        "- id: ha_heartbeat\n"
        "  alias: HA heartbeat\n"
    )
    assert expected_automation_ids(text) == {"bedroom_presence_on", "ha_heartbeat"}


def test_automation_load_errors_flags_missing_and_unavailable():
    # fact: .claude/skills/ha-edit-automation/SKILL.md#5. Deploy + confirm it loaded
    # fact: .claude/agents/home-assistant-engineer.md#Method
    from diagnostics.probe_lib.ha import automation_load_errors

    expected = {"a_loaded", "b_missing", "c_unavailable", "d_disabled"}
    live: list[JsonObject] = [
        {"entity_id": "automation.a", "state": "on", "attributes": {"id": "a_loaded"}},
        {
            "entity_id": "automation.c",
            "state": "unavailable",
            "attributes": {"id": "c_unavailable"},
        },
        {
            "entity_id": "automation.d",
            "state": "off",
            "attributes": {"id": "d_disabled"},
        },
        {
            "entity_id": "automation.x",
            "state": "on",
            "attributes": {"id": "cruft_not_in_file"},
        },
    ]
    errs = automation_load_errors(expected, live)
    assert errs == [
        "automation b_missing is defined in files/automations/ but did not load",
        "automation c_unavailable loaded but is unavailable (config error at load)",
    ]


GONE = {"state": "unavailable", "attributes": {"restored": True}}
DOWN = {"state": "unavailable", "attributes": {}}


def test_verify_entities_fails_on_a_restored_id_and_an_absent_one(monkeypatch, capsys):
    with open(ha.EXTERNAL_ENTITIES_YAML, encoding="utf-8") as f:
        down, removed, missing, *others = sorted(ha.snapshot_entity_ids(f.read()))
    states = [{"entity_id": e, "state": "on", "attributes": {}} for e in others]
    states += [{"entity_id": down, **DOWN}, {"entity_id": removed, **GONE}]

    def run(argv, **_):
        reply = "token\n" if argv[0] == "sops" else json.dumps(states)
        return subprocess.CompletedProcess(argv, 0, reply, "")

    monkeypatch.setattr(subprocess, "run", run)
    ns = argparse.Namespace(ha_cmd="verify-entities", dry_run=False)
    assert ha.run_ha(ns) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0].endswith("1 absent, 1 restored")
    assert f"  {down}\n" not in out
    absent, restored = out.split("Restored, ")
    assert f"  {missing}\n" in absent and f"  {removed}\n" not in absent
    assert f"  {removed}\n" in restored and "do not refresh" in restored


def test_verify_automations_path_exists():
    """The gate's source file must actually be readable.

    This assertion is the whole point: a stale AUTOMATIONS_YAML path would make `probe.py
    ha verify-automations` raise FileNotFoundError every time it ran. The parse test above
    passed throughout, because it never opens the file. Reading it here means a future
    move of the role breaks a test instead of the post-deploy gate.
    """
    from diagnostics.probe_lib.ha import (
        AUTOMATIONS_DIR,
        automations_source_text,
        expected_automation_ids,
    )

    assert os.path.isdir(AUTOMATIONS_DIR), f"{AUTOMATIONS_DIR} is not a directory"
    ids = expected_automation_ids(automations_source_text())
    assert len(ids) > 1, "no automation ids parsed from the git-managed source"


def test_automations_source_text_rejects_empty_dir(tmp_path):
    # An empty directory must not read as "expect nothing": that gate passes on anything.
    from diagnostics.probe_lib.ha import automations_source_text

    with pytest.raises(FileNotFoundError, match="no \\*\\.yaml"):
        automations_source_text(str(tmp_path))


def test_automations_source_text_concatenates_every_file(tmp_path):
    from diagnostics.probe_lib.ha import (
        automations_source_text,
        expected_automation_ids,
    )

    (tmp_path / "b.yaml").write_text("- id: two\n")
    (tmp_path / "a.yaml").write_text("- id: one\n")
    (tmp_path / "notes.txt").write_text("- id: ignored\n")
    assert expected_automation_ids(automations_source_text(str(tmp_path))) == {
        "one",
        "two",
    }


def test_tls_context_states_the_protocol_floor():
    import ssl

    assert ha.tls_context().minimum_version == ssl.TLSVersion.TLSv1_2


# `ha_curl_argv` has no `--fail`, so a rejected token reaches every HA read as a 200 body.
def _sops_ok_curl_401(argv, **_kwargs):
    stdout = "example.test" if argv[0] == "sops" else "401: Unauthorized"
    return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")


@pytest.mark.parametrize(
    "argv",
    [
        ["ha", "trace", "x"],
        ["ha", "verify-automations"],
        ["ha", "verify-entities"],
        ["ha", "automation", "x"],
        ["ha-state"],
        None,  # ha_state_model.py refresh
    ],
)
def test_ha_reads_exit_with_the_server_s_words_on_a_401(monkeypatch, argv):
    from diagnostics.probe_lib.subcommands import build_parser
    from home_assistant import ha_state_model

    monkeypatch.setattr(subprocess, "run", _sops_ok_curl_401)
    if argv is None:
        call = ha_state_model.cmd_refresh
    else:
        ns = build_parser().parse_args(argv)
        run = ha.run_ha_state if argv == ["ha-state"] else ha.run_ha
        call = lambda: run(ns)
    # NonJsonResponse is a SystemExit, so uncaught it prints its message, not a traceback.
    with pytest.raises(observability.NonJsonResponse) as exc:
        call()
    assert "401: Unauthorized" in str(exc.value)


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_ha_state_error_page_is_unreadable_with_or_without_json(
    monkeypatch, capsys, extra
):
    """`--json` must not print the error page as the document and exit 0."""
    from diagnostics.probe_lib.subcommands import build_parser

    page = "<html>502 Bad Gateway</html>"

    def run(argv, **_):
        reply = "example.test\n" if "--extract" in argv else page
        return subprocess.CompletedProcess(argv, 0, reply, "")

    monkeypatch.setattr(subprocess, "run", run)
    ns = build_parser().parse_args(["ha", "state", "fan.tower_fan", *extra])
    with pytest.raises(observability.Unreadable):
        ha.run_ha(ns)
    out, err = capsys.readouterr()
    assert page in err and page not in out

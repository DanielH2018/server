"""`probe.py ha ...`: live Home Assistant state, and the alias-slug-vs-id trap.

An automation's alias slug is not its id, and looking one up by the other returns nothing rather
than erroring — which reads as "the automation did not fire". `match_automation` is what closes
that, and the WebSocket codec and trace parser are what `ha why` / `ha trace` are built on.
"""

import argparse
import json
import socket
import ssl
import subprocess

import pytest

from diagnostics.probe_lib import core
from lib import observability
from diagnostics.probe_lib import ha
from lib.json_types import JsonObject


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
    # Renamed in the UI, so the friendly name's slug is neither the id nor the entity_id's.
    _auto("automation.co2_alert", "co2_high", "Stale Air Warning"),
]


@pytest.mark.parametrize(
    ("query", "entity"),
    [
        ("bedroom_presence_on", "automation.bedroom_presence_on"),
        ("bedroom_fan_temperature", "automation.bedroom_fan_temperature_control"),
        ("stale_air_warning", "automation.co2_alert"),
        ("automation.bedroom_presence_on", "automation.bedroom_presence_on"),
        ("does_not_exist", None),
    ],
    ids=["entity-slug", "id", "friendly-name-slug", "full-entity-id", "unknown"],
)
def test_match_automation_finds_it_by_id_slug_or_entity_id(
    query: str, entity: str | None
):
    # fact: .claude/skills/ha-edit-automation/SKILL.md#The live API
    # fact: .claude/skills/ha-edit-automation/SKILL.md#The verification traps
    found = ha.match_automation(_HA_STATES, query)
    assert (found and found["entity_id"]) == entity


@pytest.mark.parametrize("host", [None, "daniel-server"], ids=["local", "over-ssh"])
def test_the_token_reaches_curl_on_stdin_and_never_in_argv(monkeypatch, host):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs["input"]))
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", run)
    config = ha.ha_curl_config("TOKEN-SENTINEL")
    core.config_get("http://h:8123/api/states/x", config, host=host)
    [(argv, stdin)] = calls
    assert (argv[0] == "ssh") == (host is not None)
    assert "TOKEN-SENTINEL" not in " ".join(argv)
    assert "TOKEN-SENTINEL" in stdin


# The longer run fills a frame past 125 bytes, which carries its length in two more.
RUNS = {"old": {"trigger": "an old run"}, "new": {"trigger": "x" * 300}}


class FakeHomeAssistant:
    """The socket of a Home Assistant that stores two runs of one automation, oldest first."""

    def __init__(self) -> None:
        self.unread = b""

    def _reply(self, message: dict) -> None:
        body = json.dumps(message).encode()
        n = len(body)
        size = bytes([n]) if n < 126 else bytes([126]) + n.to_bytes(2, "big")
        self.unread += b"\x81" + size + body

    def sendall(self, data: bytes) -> None:
        if data.startswith(b"GET "):
            self.unread += b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
            return self._reply({"type": "auth_required"})
        mask, masked = data[2:6], data[6:]
        asked = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(masked)))
        if asked["type"] == "auth":
            return self._reply({"type": "auth_ok"})
        if asked["type"] == "trace/list":
            return self._reply({"result": [{"run_id": run} for run in RUNS]})
        return self._reply({"result": RUNS[asked["run_id"]]})

    def recv(self, size: int) -> bytes:
        chunk, self.unread = self.unread[:size], self.unread[size:]
        return chunk

    def close(self) -> None: ...


def test_ha_trace_fetches_the_newest_stored_run(monkeypatch):
    fake = FakeHomeAssistant()
    monkeypatch.setattr(socket, "create_connection", lambda *_, **__: fake)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", lambda _self, raw, **__: raw)
    assert ha.ha_trace("ha.local", "token", "co2_high") == RUNS["new"]


_TRACE_BLOCKED: JsonObject = {
    "trigger": "state of binary_sensor.aqara_fp300_presence",
    "trace": {
        "trigger/0": [{"path": "trigger/0", "result": {}}],
        "condition/0": [{"path": "condition/0", "result": {"result": False}}],
    },
    "error": "boom",
}


def test_format_trace_marks_the_failed_condition_and_the_error():
    out = ha.format_trace(_TRACE_BLOCKED)
    assert "binary_sensor.aqara_fp300_presence" in out
    assert "condition/0" in out
    assert "FAIL" in out
    assert "error: boom" in out


def test_automation_load_errors_flags_missing_and_unavailable():
    # fact: .claude/skills/ha-edit-automation/SKILL.md#5. Deploy + confirm it loaded
    # fact: .claude/agents/home-assistant-engineer.md#Method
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
    errs = ha.automation_load_errors(expected, live)
    assert errs == [
        "automation b_missing is defined in files/automations/ but did not load",
        "automation c_unavailable loaded but is unavailable (config error at load)",
    ]


GONE = {"state": "unavailable", "attributes": {"restored": True}}
DOWN = {"state": "unavailable", "attributes": {}}


def _run_ha_with_states(monkeypatch, ha_cmd: str, states: list[dict]) -> int:
    """Run `ha <ha_cmd>` against a Home Assistant whose live states are `states`."""

    def run(argv, **_):
        reply = "token\n" if argv[0] == "sops" else json.dumps(states)
        return subprocess.CompletedProcess(argv, 0, reply, "")

    monkeypatch.setattr(subprocess, "run", run)
    return ha.run_ha(argparse.Namespace(ha_cmd=ha_cmd, dry_run=False))


def test_verify_entities_fails_on_a_restored_id_and_an_absent_one(monkeypatch, capsys):
    with open(ha.EXTERNAL_ENTITIES_YAML, encoding="utf-8") as f:
        down, removed, missing, *others = sorted(ha.snapshot_entity_ids(f.read()))
    states = [{"entity_id": e, "state": "on", "attributes": {}} for e in others]
    states += [{"entity_id": down, **DOWN}, {"entity_id": removed, **GONE}]

    assert _run_ha_with_states(monkeypatch, "verify-entities", states) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0].endswith("1 absent, 1 restored")
    assert f"  {down}\n" not in out
    absent, restored = out.split("Restored, ")
    assert f"  {missing}\n" in absent and f"  {removed}\n" not in absent
    assert f"  {removed}\n" in restored and "do not refresh" in restored


def test_verify_automations_fails_when_a_defined_automation_did_not_load(
    monkeypatch, capsys
):
    defined = ha.expected_automation_ids(ha.automations_source_text())
    missing, *loaded = sorted(defined)
    states = [_auto(f"automation.{_id}", _id, _id) for _id in loaded]
    assert _run_ha_with_states(monkeypatch, "verify-automations", states) == 1
    [error] = capsys.readouterr().out.splitlines()
    assert error.startswith(f"automation {missing} is defined")


def test_automations_source_text_rejects_empty_dir(tmp_path):
    # An empty directory must not read as "expect nothing": that gate passes on anything.
    with pytest.raises(FileNotFoundError, match="no \\*\\.yaml"):
        ha.automations_source_text(str(tmp_path))


def test_the_expected_ids_are_the_top_level_ones_of_every_file(tmp_path):
    (tmp_path / "b.yaml").write_text("- id: two\n")
    (tmp_path / "a.yaml").write_text(
        "- id: one\n  trigger:\n    - id: co2_bad\n      platform: state\n"
    )
    (tmp_path / "notes.txt").write_text("- id: ignored\n")
    text = ha.automations_source_text(str(tmp_path))
    assert ha.expected_automation_ids(text) == {"one", "two"}


def test_tls_context_states_the_protocol_floor():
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

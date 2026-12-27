"""The recorder excludes automations and scripts by entity, never by domain.

The recorder drops every event whose data.entity_id an exclude matches, so a domain exclude also
drops each automation_triggered and script_started event, and the logbook loses which automation
changed a light. An excluded entity id that no longer exists excludes nothing.
"""

from pathlib import Path

from home_sim import load_yaml

ROLE = Path(__file__).resolve().parents[2]


def _recorder_exclude() -> dict:
    return load_yaml(ROLE / "files" / "configuration.yaml")["recorder"]["exclude"]


def test_no_automation_or_script_domain_exclude():
    # fact: .claude/skills/ha-edit-automation/SKILL.md#The live API
    domains = _recorder_exclude().get("domains") or []
    assert "automation" not in domains
    assert "script" not in domains


def test_excluded_automations_and_scripts_exist():
    known = set(load_yaml(ROLE / "state" / "external_entities.yml")["entities"])
    excluded = [
        e
        for e in _recorder_exclude()["entities"]
        if e.split(".")[0] in ("automation", "script")
    ]
    assert "automation.ha_heartbeat" in excluded
    assert set(excluded) <= known

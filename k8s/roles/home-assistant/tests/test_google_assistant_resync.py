"""The Google Assistant resync after start waits until the pod's Service endpoint exists.

HomeGraph's requestSync calls HA back at /api/google_assistant, so a sync sent before the
readiness probe passes fails with a 500.
"""

from datetime import timedelta
from pathlib import Path

import yaml

from _k8s_render import pod_spec, rendered_role_docs

FILES = Path(__file__).resolve().parent.parent / "files"


def _resync() -> dict:
    automations = yaml.safe_load((FILES / "automations" / "system.yaml").read_text())
    return next(
        a for a in automations if a.get("id") == "google_assistant_resync_after_start"
    )


def _readiness_probe() -> dict:
    deployments = [
        doc
        for _role, _name, doc in rendered_role_docs("home-assistant")
        if doc["kind"] == "Deployment"
    ]
    (container,) = [
        c
        for c in pod_spec(deployments[0])["containers"]
        if c["name"] == "home-assistant"
    ]
    return container["readinessProbe"]


def _delay(automation: dict) -> timedelta:
    (step,) = [step for step in automation["action"] if "delay" in step]
    hours, minutes, seconds = (int(part) for part in step["delay"].split(":"))
    return timedelta(hours=hours, minutes=minutes, seconds=seconds)


def test_the_resync_runs_on_every_start_and_syncs_every_linked_account():
    automation = _resync()
    assert automation["trigger"] == [{"platform": "homeassistant", "event": "start"}]
    assert automation["action"][-1] == {"service": "google_assistant.reload"}


def test_the_resync_waits_out_the_readiness_probe():
    probe = _readiness_probe()
    ready_by = timedelta(
        seconds=probe["initialDelaySeconds"] + 2 * probe["periodSeconds"]
    )
    assert _delay(_resync()) > ready_by

"""Guard: the pods that ran out their grace on daniel-server stop well inside it.

A host shutdown tells the storage pods to stop once the ordinary pods end. A pod that holds a
volume to the end of its 30-second grace unmounts it while Longhorn goes away, and the kernel then
waits 120 seconds for the disk.

Run: uv run pytest tests/k8s/workloads/test_volume_pods_stop_early.py
"""

import pytest
from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import pod_spec, rendered_role_docs


def _pod(role: str, name: str) -> dict:
    [deployment] = [
        doc
        for _, _, doc in rendered_role_docs(role)
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == name
    ]
    return pod_spec(deployment)


@pytest.mark.parametrize("role", ["freshrss", "prowlarr", "speedtest"])
def test_root_s6_can_signal_the_app_user(role: str) -> None:
    [container] = [c for c in _pod(role, role)["containers"] if c["name"] == role]
    assert "KILL" in container["securityContext"]["capabilities"]["add"]


def test_tempo_stops_waiting_for_its_scheduler_inside_the_pods_grace() -> None:
    [config] = [
        as_object(yaml_fast.safe_load(text), "tempo config")
        for _, _, doc in rendered_role_docs("observability")
        if doc["kind"] == "ConfigMap"
        for text in doc["data"].values()
        if "\nbackend_worker:" in text
    ]
    worker = as_object(config["backend_worker"], "backend_worker")
    wait = int(str(worker["finish_on_shutdown_timeout"]).removesuffix("s"))
    grace = _pod("observability", "tempo").get("terminationGracePeriodSeconds", 30)
    assert wait <= grace / 3


def test_the_tft_pod_whose_processes_ignore_sigterm_has_a_short_grace() -> None:
    assert _pod("tft-assistant", "tft-assistant")["terminationGracePeriodSeconds"] <= 10

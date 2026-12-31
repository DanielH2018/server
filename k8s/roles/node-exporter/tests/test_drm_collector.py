"""node-exporter collects GPU readings and each host's own network devices.

Run: uv run pytest k8s/roles/node-exporter/tests/test_drm_collector.py
"""

import re

import pytest

from _k8s_render import rendered_k8s_text
from lib import yaml_fast
from lib.json_types import as_object


def _args() -> list[str]:
    docs: list[dict] = [
        as_object(d, "daemonset.yaml")
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("node-exporter", "daemonset.yaml")
        )
        if d
    ]
    [ds] = docs
    containers = {c["name"]: c for c in ds["spec"]["template"]["spec"]["containers"]}
    return containers["node-exporter"]["args"]


def test_the_exporter_enables_the_drm_collector():
    assert "--collector.drm" in _args()


@pytest.mark.parametrize(
    "flag",
    ["--collector.netclass.ignored-devices", "--collector.netdev.device-exclude"],
)
def test_only_a_pods_virtual_cable_is_left_out(flag):
    [value] = [arg.split("=", 1)[1] for arg in _args() if arg.startswith(f"{flag}=")]
    devices = ["veth0a1b2c3d", "eno1", "enp88s0", "wlp4s0", "wlo1", "cni0", "flannel.1"]
    assert [d for d in devices if re.search(value, d)] == ["veth0a1b2c3d"]

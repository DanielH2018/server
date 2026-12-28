"""node-exporter collects GPU readings, which its `drm` collector leaves off by default.

Run: uv run pytest k8s/roles/node-exporter/tests/test_drm_collector.py
"""

from _k8s_render import rendered_k8s_text
from lib import yaml_fast
from lib.json_types import as_object


def test_the_exporter_enables_the_drm_collector():
    docs: list[dict] = [
        as_object(d, "daemonset.yaml")
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("node-exporter", "daemonset.yaml")
        )
        if d
    ]
    [ds] = docs
    containers = {c["name"]: c for c in ds["spec"]["template"]["spec"]["containers"]}
    assert "--collector.drm" in containers["node-exporter"]["args"]

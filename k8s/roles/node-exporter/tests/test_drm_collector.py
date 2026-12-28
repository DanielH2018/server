"""The GPU panels and the nightly GPU rollup read `node_drm_*`, a collector off by default.

Run: uv run pytest k8s/roles/node-exporter/tests/test_drm_collector.py
"""

from _helpers import K8S_ROLES
from _k8s_render import rendered_k8s_text
from lib import yaml_fast
from lib.json_types import as_object

READERS = (
    "observability/files/dashboards/Infrastructure/hardware-thermal.json",
    "airflow/files/dags/homelab_warehouse/prom_series.py",
)


def test_the_exporter_enables_the_collector_its_readers_query():
    for reader in READERS:
        assert "node_drm_" in (K8S_ROLES / reader).read_text(), reader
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

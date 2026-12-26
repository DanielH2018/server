"""valheim-stats' pod runs its script from the ConfigMap game-stats' builder writes.

The script imports `stats_lib`, so the ConfigMap carries both.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_game_stats_restart.py
"""

import json

from lib import yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer import homelab_render

TAG = "game-stats"
FILES = K8S_ROLES / TAG / "files"
POD, CONFIG_MAP, ENTRY = "valheim-stats", "valheim-stats-script", "valheim_stats.py"
# A client-side apply copies the object into an annotation capped at
# 262144 bytes. Half of it leaves room for the scripts to grow before the apply is refused.
ANNOTATION_BUDGET = 262144 // 2


def test_the_pod_runs_its_script_from_its_config_map(tmp_path):
    assert homelab_render.cluster(tmp_path / "out", [TAG], None) == RENDER_OK
    paths = list((tmp_path / "out" / "cluster" / TAG).glob("*.yaml"))
    assert len(paths) >= 2
    docs: list[dict] = [
        as_object(doc, path.name)
        for path in paths
        for doc in yaml_fast.safe_load_all(path.read_text())
        if doc
    ]
    objects = {(d["kind"], d["metadata"]["name"]): d for d in docs if "metadata" in d}
    config_map = objects[("ConfigMap", CONFIG_MAP)]
    for key in (ENTRY, "stats_lib.py"):
        held = config_map["data"][key].rstrip("\n")
        assert held == (FILES / key).read_text().rstrip("\n"), key
    assert len(json.dumps(config_map)) < ANNOTATION_BUDGET
    spec = objects[("Deployment", POD)]["spec"]["template"]["spec"]
    (volume,) = [
        v["name"]
        for v in spec["volumes"]
        if v.get("configMap", {}).get("name") == CONFIG_MAP
    ]
    container = spec["containers"][0]
    mounts = {m["name"]: m["mountPath"] for m in container["volumeMounts"]}
    assert container["command"][-1] == f"{mounts[volume]}/{ENTRY}"

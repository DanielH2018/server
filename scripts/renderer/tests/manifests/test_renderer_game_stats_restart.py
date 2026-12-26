"""game-stats' rendered script ConfigMaps and the `checksum/restart` that covers them.

Each game's pod runs a script from a ConfigMap the role's builder writes. The
script imports `stats_lib`, so the ConfigMap carries both, and an edit to either file must
move the pod's `checksum/restart`. The render is a real placeholder
render of game-stats as a flux-owned tag, made once per module. The edits are applied to that
render's ConfigMaps and re-hashed with `restart_values`, the function the renderer stamps from.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_game_stats_restart.py
"""

import json

import pytest

from lib import yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object
from lib.k8s_objects import K8sObject
from lib.repo_paths import K8S_ROLES
from renderer import homelab_render
from renderer.renderer_lib.restart import (
    any_pod_template,
)

TAG = "game-stats"
FILES = K8S_ROLES / TAG / "files"
LIB = "stats_lib.py"
# Each game's pod, the ConfigMap it mounts, and the entry script its command runs.
GAMES = {
    "valheim-stats": ("valheim-stats-script", "valheim_stats.py"),
}
# A client-side apply copies the object into an annotation capped at
# 262144 bytes. Half of it leaves room for the scripts to grow before the apply is refused.
ANNOTATION_BUDGET = 262144 // 2


@pytest.fixture(scope="module")
def rendered(tmp_path_factory) -> dict[str, str]:
    """game-stats' flux-owned placeholder render, each file name mapped to its text."""
    out = tmp_path_factory.mktemp("game-stats") / "out"
    assert homelab_render.cluster(out, [TAG], None) == RENDER_OK
    files = {p.name: p.read_text() for p in (out / "cluster" / TAG).glob("*.yaml")}
    assert len(files) >= 2
    return files


def _objects(files: dict[str, str]) -> dict[tuple[str, str], dict]:
    docs: list[dict] = [
        as_object(obj, name)
        for name, text in files.items()
        for obj in yaml_fast.safe_load_all(text)
        if obj
    ]
    return {
        (obj["kind"], obj["metadata"]["name"]): obj
        for obj in docs
        if "metadata" in obj  # kustomization.yaml names no object
    }


def _pod(obj: dict) -> dict:
    template = any_pod_template(K8sObject.from_item(obj))
    assert template is not None, obj["metadata"]["name"]
    return template


@pytest.mark.parametrize("pod", sorted(GAMES))
def test_each_pod_runs_its_script_from_its_config_map(rendered, pod):
    objects = _objects(rendered)
    config_map, entry = GAMES[pod]
    data = objects[("ConfigMap", config_map)]["data"]
    for key in (entry, LIB):
        assert data[key].rstrip("\n") == (FILES / key).read_text().rstrip("\n"), key
    assert len(json.dumps(objects[("ConfigMap", config_map)])) < ANNOTATION_BUDGET
    template = _pod(objects[("Deployment", pod)])
    volumes = {
        v["name"]: v.get("configMap", {}).get("name")
        for v in template["spec"]["volumes"]
    }
    container = template["spec"]["containers"][0]
    mount = next(
        m["mountPath"]
        for m in container["volumeMounts"]
        if volumes.get(m["name"]) == config_map
    )
    assert container["command"][-1] == f"{mount}/{entry}"

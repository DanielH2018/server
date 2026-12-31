"""The bridges' script ConfigMaps are rendered, and each pod's `checksum/restart` covers them.

A ConfigMap staged on the node by a task, outside the render, leaves `checksum/restart` blind
to a module edit under Flux. monitor-bridge's render holds one ConfigMap per module, projected
into the pod's /app, and autofix-bridge's holds one ConfigMap.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_monitor_bridge_script.py
"""

import json

import pytest

from lib import secret_store, yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object
from lib.k8s_objects import K8sObject
from lib.repo_paths import K8S_ROLES, SCRIPTS
from renderer import homelab_render
from renderer.renderer_lib.placeholders import references
from renderer.renderer_lib.pod_names import pod_references, pod_template
from renderer.renderer_lib.restart import RESTART_ANNOTATION, restart_values

# Some modules of each bridge, by the key each ships under: its role's own and a shared one.
MODULES = {
    "monitor-bridge": {
        "checks_b2.py": K8S_ROLES / "monitor-bridge/files/checks/b2.py",
        "deploy_tools_forge_state.py": SCRIPTS / "deploy_tools/forge_state.py",
    },
    "autofix-bridge": {
        "autofix.py": K8S_ROLES / "autofix-bridge/files/autofix.py",
        "bridge_common.py": K8S_ROLES / "monitor-bridge/files/bridge/common.py",
        "lib_check_exporter.py": SCRIPTS / "lib/check_exporter.py",
    },
}
CONFIG_MAP_FILE = "script-configmap.yaml"
# A client-side apply copies each object into a
# `last-applied-configuration` annotation capped at 262144 bytes. Half of it leaves room for a
# module to grow before the apply is refused, the budget game-stats' ConfigMaps keep too.
ANNOTATION_CAP = 262144
ANNOTATION_BUDGET = ANNOTATION_CAP // 2


@pytest.fixture(scope="module")
def rendered(tmp_path_factory) -> dict[str, dict[str, str]]:
    """Each bridge's files, from one flux-owned render of both."""
    out = tmp_path_factory.mktemp("bridges") / "out"
    assert homelab_render.cluster(out, list(MODULES), None) == RENDER_OK
    files = {
        tag: {p.name: p.read_text() for p in (out / "cluster" / tag).glob("*.yaml")}
        for tag in MODULES
    }
    assert all(len(names) >= 2 for names in files.values())
    return files


def _config_maps(files: dict[str, str]) -> list[dict]:
    return [
        as_object(obj, CONFIG_MAP_FILE)
        for obj in yaml_fast.safe_load_all(files[CONFIG_MAP_FILE])
        if obj
    ]


def _deployment(files: dict[str, str]) -> dict:
    (deployment,) = [
        obj
        for text in files.values()
        for obj in yaml_fast.safe_load_all(text)
        if isinstance(obj, dict) and obj.get("kind") == "Deployment"
    ]
    return deployment


@pytest.mark.parametrize("tag", MODULES)
def test_a_bridges_config_maps_carry_its_modules_byte_for_byte(rendered, tag):
    shipped = {
        k: v for cm in _config_maps(rendered[tag]) for k, v in cm["data"].items()
    }
    for key, path in MODULES[tag].items():
        assert shipped[key] == path.read_text()


def test_the_projected_volume_names_exactly_the_rendered_config_maps(rendered):
    """The name derivation sits in two templates; a drift between them is a pod that never
    starts, because a projected source naming an absent ConfigMap blocks the mount."""
    files = rendered["monitor-bridge"]
    template = pod_template(K8sObject.from_item(_deployment(files)))
    assert template is not None
    mounted = {name for kind, name in pod_references(template) if kind == "ConfigMap"}
    config_maps = _config_maps(files)
    assert all(len(cm["data"]) == 1 for cm in config_maps)
    held = {cm["metadata"]["name"] for cm in config_maps}
    assert mounted == held
    assert "monitor-bridge-script-checks-b2" in held


def _over_budget(config_maps: list[dict]) -> dict[str, int]:
    """Each ConfigMap whose JSON is longer than `ANNOTATION_BUDGET`, mapped to that length."""
    sizes = {cm["metadata"]["name"]: len(json.dumps(cm)) for cm in config_maps}
    return {name: size for name, size in sizes.items() if size > ANNOTATION_BUDGET}


def test_every_config_map_stays_under_the_annotation_budget(rendered):
    config_maps = _config_maps(rendered["monitor-bridge"])
    assert _over_budget(config_maps) == {}, (
        f"these exceed {ANNOTATION_BUDGET} bytes as JSON; split the module"
    )
    padded = {**config_maps[0], "data": {"padding.py": "#" * ANNOTATION_BUDGET}}
    assert list(_over_budget([padded])) == [padded["metadata"]["name"]]


@pytest.mark.parametrize("tag", MODULES)
def test_the_stamped_checksum_covers_the_config_maps(rendered, tag):
    """The stamp is the value of the whole render, and not of the render without them."""

    def value(files: dict[str, str]) -> str:
        return restart_values(tag, {tag: files}, keys, secret_store.digests())[tag]

    files = rendered[tag]
    keys = sorted({key for text in files.values() for key in references(text)})
    annotations = _deployment(files)["spec"]["template"]["metadata"]["annotations"]
    without = {name: text for name, text in files.items() if name != CONFIG_MAP_FILE}
    assert annotations[RESTART_ANNOTATION] == value(files)
    assert annotations[RESTART_ANNOTATION] != value(without)

"""autofix-bridge's script ConfigMap is rendered, and its reader's `checksum/restart` covers it.

A ConfigMap staged on the node by a task, outside the render, leaves `checksum/restart` blind
to a module edit under Flux. These tests render the tag as flux-owned through
`homelab_render.cluster`.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_autofix_bridge_script.py
"""

import pytest

from lib import secret_store, yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object_list
from lib.repo_paths import K8S_ROLES, SCRIPTS
from renderer import homelab_render
from renderer.renderer_lib.placeholders import references
from renderer.renderer_lib.restart import (
    RESTART_ANNOTATION,
    restart_values,
)

TAG = "autofix-bridge"
CONFIG_MAP = "autofix-bridge-script"
CONFIG_MAP_FILE = "script-configmap.yaml"
# One module of the role, one of monitor-bridge and one of scripts/, each key with its source.
MODULES = {
    "autofix.py": K8S_ROLES / "autofix-bridge/files/autofix.py",
    "bridge_common.py": K8S_ROLES / "monitor-bridge/files/bridge/common.py",
    "lib_check_exporter.py": SCRIPTS / "lib/check_exporter.py",
}


def _files(out) -> dict[str, str]:
    files = {
        p.name: p.read_text() for p in sorted((out / "cluster" / TAG).glob("*.yaml"))
    }
    assert files, "the render wrote no file"
    return files


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    """The tag's flux-owned render, and the secret keys it references."""
    out = tmp_path_factory.mktemp("autofix-bridge") / "out"
    assert homelab_render.cluster(out, [TAG], None) == RENDER_OK
    files = _files(out)
    return files, sorted({key for text in files.values() for key in references(text)})


def _deployment(files: dict[str, str]) -> dict:
    (deployment,) = [
        obj
        for text in files.values()
        for obj in yaml_fast.safe_load_all(text)
        if isinstance(obj, dict) and obj.get("kind") == "Deployment"
    ]
    return deployment


def _value(files: dict[str, str], keys) -> str:
    return restart_values(TAG, {TAG: files}, keys, secret_store.digests())[TAG]


def test_the_config_map_carries_its_modules_byte_for_byte(rendered):
    files, _ = rendered
    config_maps: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all(files[CONFIG_MAP_FILE])), CONFIG_MAP_FILE
    )
    (config_map,) = config_maps
    assert config_map["metadata"]["name"] == CONFIG_MAP
    for key, path in MODULES.items():
        assert config_map["data"][key] == path.read_text()


def test_the_stamped_checksum_covers_the_config_map(rendered):
    """The renderer's stamp is `_value` of the render, and differs from the value of the same
    render without the ConfigMap, the shape it had while a task applied it."""
    files, keys = rendered
    annotations = _deployment(files)["spec"]["template"]["metadata"]["annotations"]
    without = {name: text for name, text in files.items() if name != CONFIG_MAP_FILE}
    assert annotations[RESTART_ANNOTATION] == _value(files, keys)
    assert annotations[RESTART_ANNOTATION] != _value(without, keys)

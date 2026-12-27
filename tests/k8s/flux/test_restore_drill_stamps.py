"""The `longhorn-restore-drill` tag renders an empty stamp ConfigMap that Flux creates once and keeps (H2.3b).

The drill's rotation, retry and seen state moves into `longhorn-restore-drill-stamps` (H2.3c),
and no render can restore it. Two annotations protect it. `ssa: IfNotPresent` stops Flux
reverting the drill's writes. `prune: disabled` keeps the object when a revert or a render bug
drops it from the tag, which prunes like any per-tag Kustomization.

Run: uv run pytest tests/k8s/flux/test_restore_drill_stamps.py
"""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object

TAG = "longhorn-restore-drill"


def _stamps() -> dict:
    (doc,) = yaml_fast.safe_load_all(render_role_template(TAG, "stamps-configmap.yaml"))
    return as_object(doc, "stamps-configmap.yaml")


def test_the_stamp_configmap_renders_empty_with_both_annotations():
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#At a glance
    doc = _stamps()
    assert doc["kind"] == "ConfigMap"
    assert doc["metadata"]["name"] == "longhorn-restore-drill-stamps"
    assert doc["metadata"]["annotations"] == {
        "kustomize.toolkit.fluxcd.io/ssa": "IfNotPresent",
        "kustomize.toolkit.fluxcd.io/prune": "disabled",
    }
    assert "data" not in doc and "binaryData" not in doc

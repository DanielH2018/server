"""The `longhorn-restore-drill` tag renders an empty stamp ConfigMap that Flux creates once and keeps (H2.3b).

From H2.3d the tag also renders the drill's CronJob, a second named member of the per-tag census.

The drill's rotation, retry and seen state moves into `longhorn-restore-drill-stamps` (H2.3c),
and no render can restore it. Two annotations protect it. `ssa: IfNotPresent` stops Flux
reverting the drill's writes. `prune: disabled` keeps the object when a revert or a render bug
drops it from the tag, which prunes like any per-tag Kustomization.

Run: uv run pytest tests/k8s/flux/test_restore_drill_stamps.py
"""

from deploy_tools import bundle_census
from _helpers import load_defaults
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import k8s_tags
from lib.repo_paths import K3S_HOST_CHECKS, K8S_ROLES, K8S_SERVICES
from renderer import homelab_render
from renderer.renderer_lib.bundle import kustomization_text

ROLE = K8S_ROLES / "longhorn-restore-drill"
TAG = "longhorn-restore-drill"


def _stamps() -> dict:
    (doc,) = yaml_fast.safe_load_all(
        render_role_template(TAG, "stamps-configmap.yaml.j2")
    )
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


def test_the_stamp_namespace_equals_the_host_drills():
    """A mirrored pair: the host drill reads the `k3s-host-checks` key until H2.3f."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#At a glance
    drill = load_defaults(ROLE)["longhorn_drill_namespace"]
    host = load_defaults(K3S_HOST_CHECKS)["k3s_longhorn_restore_drill_namespace"]
    assert drill == host == _stamps()["metadata"]["namespace"]


def test_the_tag_is_a_k8s_tag_and_waits_on_longhorn():
    services: dict = as_object(
        yaml_fast.safe_load(K8S_SERVICES.read_text()), "services.yml"
    )
    entry = next(e for e in services["containers_list"] if e["name"] == TAG)
    assert TAG in k8s_tags(K8S_SERVICES)
    # Any further field widens the entry's readers beyond the three the landing expects.
    assert entry == {
        "name": TAG,
        "depends_on": ["longhorn"],
    }


def test_the_census_finds_the_stamp_and_the_cronjob_in_the_real_render_and_flags_their_loss(
    tmp_path,
):
    out = tmp_path / "out"
    assert homelab_render.cluster(out, [TAG], None) == 0
    assert bundle_census.member_census(out, [TAG]) == []
    (out / "cluster" / TAG / "kustomization.yaml").write_text(kustomization_text([]))
    assert bundle_census.member_census(out, [TAG]) == [
        f"{TAG} renders no {kind} {name}, a named member: a "
        "plumbing tag that drops it leaves it serving with nothing managing it"
        for kind, name in (
            ("ConfigMap", "longhorn-restore-drill-stamps"),
            ("CronJob", "longhorn-restore-drill"),
        )
    ]

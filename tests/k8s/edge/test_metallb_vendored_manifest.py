"""The vendored MetalLB manifest declares the pod-template annotations the live pods carry.

Only `kubectl-client-side-apply` owns `prometheus.io/port` and `prometheus.io/scrape` on the
controller and speaker pod templates live. Flux's takeover removes a template field the render
does not declare, which rolls the controller and every speaker pod at the promote (H1.3). A
refresh to a release that drops them would do the same on the next bump, so the check runs on the
file, not only on the census before the flip.

The role's two patches give the controller and the speaker `homelab-critical`, requests and a CPU
limit, so neither pod sits at priority 0 or runs BestEffort; the tests at the bottom hold the class,
and each patch's memory request equal to its defaults key. tests/k8s/workloads/test_namespace_resource_defaults.py holds every key but
the memory limit, which the operator ruled out on 2026-11-14.

Run: uv run pytest tests/k8s/edge/test_metallb_vendored_manifest.py
"""

import copy

from _helpers import besteffort_workloads, load_defaults
from lib import yaml_fast
from lib.repo_paths import K8S_ROLES

UPSTREAM = K8S_ROLES / "metallb" / "files" / "upstream" / "metallb-native.yaml"
WORKLOADS = (("Deployment", "controller"), ("DaemonSet", "speaker"))
ANNOTATIONS = ("prometheus.io/port", "prometheus.io/scrape")


def _workloads(text: str) -> dict[tuple[str, str], dict]:
    docs: list[dict] = [d for d in yaml_fast.safe_load_all(text) if isinstance(d, dict)]
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


def _missing(workload: dict) -> list[str]:
    template = workload["spec"]["template"]["metadata"].get("annotations") or {}
    return [a for a in ANNOTATIONS if a not in template]


def test_the_vendored_file_declares_the_prometheus_template_annotations():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    found = _workloads(UPSTREAM.read_text())
    for member in WORKLOADS:
        assert member in found, f"metallb-native.yaml declares no {member}"
        assert _missing(found[member]) == [], (
            f"{member} drops {_missing(found[member])} from its pod template: the takeover "
            "would remove them live and roll every MetalLB pod"
        )


def test_a_template_without_the_annotations_is_flagged():
    controller = _workloads(UPSTREAM.read_text())[WORKLOADS[0]]
    stripped = copy.deepcopy(controller)
    del stripped["spec"]["template"]["metadata"]["annotations"]["prometheus.io/scrape"]
    assert _missing(controller) == []
    assert _missing(stripped) == ["prometheus.io/scrape"]


ROLE = K8S_ROLES / "metallb"
DEFAULTS = load_defaults(ROLE)
PATCH_KEYS = {
    ("Deployment", "controller"): "k3s_metallb_controller_memory_request",
    ("DaemonSet", "speaker"): "k3s_metallb_speaker_memory_request",
}


def _patches() -> dict[tuple[str, str], dict]:
    return _workloads(
        "\n---\n".join(
            p.read_text() for p in sorted((ROLE / "files" / "patches").glob("*.yaml"))
        )
    )


def test_no_metallb_workload_runs_besteffort():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    # An evicted speaker drops every VIP its node announces.
    assert besteffort_workloads(ROLE) == []


def test_each_patch_requests_its_defaults_value():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    # A kustomize patch is copied verbatim and cannot read a variable.
    patches = _patches()
    assert set(patches) == set(PATCH_KEYS)
    upstream = _workloads(UPSTREAM.read_text())
    for member, key in PATCH_KEYS.items():
        (container,) = patches[member]["spec"]["template"]["spec"]["containers"]
        assert container["name"] == member[1]
        assert container["name"] in {
            c["name"]
            for c in upstream[member]["spec"]["template"]["spec"]["containers"]
        }
        assert container["resources"]["requests"]["memory"] == str(DEFAULTS[key])


def test_each_metallb_workload_runs_at_homelab_critical():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    # At priority 0 a full node evicts the announcer before every classed app.
    patches = _patches()
    classes = {
        member: patches[member]["spec"]["template"]["spec"].get("priorityClassName")
        for member in WORKLOADS
    }
    assert classes == dict.fromkeys(WORKLOADS, "homelab-critical")


def test_the_unpatched_upstream_file_is_flagged(tmp_path):
    (tmp_path / "files" / "upstream").mkdir(parents=True)
    (tmp_path / "files" / "upstream" / UPSTREAM.name).write_text(UPSTREAM.read_text())
    assert besteffort_workloads(tmp_path) == sorted(PATCH_KEYS)

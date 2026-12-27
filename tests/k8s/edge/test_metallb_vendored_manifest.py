"""The role's two patches keep the MetalLB controller and speaker off BestEffort and priority 0.

Each patch's memory request equals its defaults key.
tests/k8s/workloads/test_namespace_resource_defaults.py holds every key but the memory limit,
which the operator ruled out on 2026-11-14.

Run: uv run pytest tests/k8s/edge/test_metallb_vendored_manifest.py
"""

from _helpers import besteffort_workloads, load_defaults
from lib import yaml_fast
from lib.repo_paths import K8S_ROLES

UPSTREAM = K8S_ROLES / "metallb" / "files" / "upstream" / "metallb-native.yaml"


def _workloads(text: str) -> dict[tuple[str, str], dict]:
    docs: list[dict] = [d for d in yaml_fast.safe_load_all(text) if isinstance(d, dict)]
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


ROLE = K8S_ROLES / "metallb"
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


def test_each_patch_requests_its_defaults_value():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    # A kustomize patch is copied verbatim and cannot read a variable.
    patches, defaults = _patches(), load_defaults(ROLE)
    assert set(patches) == set(PATCH_KEYS)
    for member, key in PATCH_KEYS.items():
        (container,) = patches[member]["spec"]["template"]["spec"]["containers"]
        assert container["name"] == member[1]
        assert container["resources"]["requests"]["memory"] == str(defaults[key])


def test_no_metallb_workload_runs_besteffort():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    # An evicted speaker drops every VIP its node announces.
    assert besteffort_workloads(ROLE) == []


def test_each_metallb_workload_runs_at_homelab_critical():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    # At priority 0 a full node evicts the announcer before every classed app.
    classes = {
        member: patch["spec"]["template"]["spec"].get("priorityClassName")
        for member, patch in _patches().items()
    }
    assert classes == dict.fromkeys(PATCH_KEYS, "homelab-critical")


def test_the_unpatched_upstream_file_is_flagged(tmp_path):
    (tmp_path / "files" / "upstream").mkdir(parents=True)
    (tmp_path / "files" / "upstream" / UPSTREAM.name).write_text(UPSTREAM.read_text())
    assert besteffort_workloads(tmp_path) == sorted(PATCH_KEYS)

"""PVC and claim accounting: which volumes a role renders and mounts, read from the shared render.

Consumed by `test_k8s_autodeploy_guard.py`.
"""

from pathlib import Path

from _autodeploy import _role_defaults
from _k8s_render import rendered_role_docs
from lib.k8s_yaml import find_claim_name_refs


def _role_docs(role: Path) -> list[dict]:
    """The documents `role` renders, from the shared tree render."""
    return [doc for _role, _file, doc in rendered_role_docs(role.name) if doc]


def _rendered_pvc_claims(role: Path) -> set[str]:
    """The names of the PersistentVolumeClaims `role` renders."""
    return {
        doc["metadata"]["name"]
        for doc in _role_docs(role)
        if doc["kind"] == "PersistentVolumeClaim"
    }


def _snapshot_pvcs(role: Path) -> set[str]:
    """The claims `role` declares in `k8s_autodeploy_snapshot_pvcs`."""
    return set(_role_defaults(role).get("k8s_autodeploy_snapshot_pvcs") or [])


def _migrating_state(role: Path) -> bool:
    """Whether `role` has the shape volume-snapshot exists for.

    `strategy: Recreate` against at least one claim the role renders, read off the render and
    not off `k8s_autodeploy_reason`. The access mode is not read: a Recreate role that rendered
    a ReadWriteMany claim would be flagged too.
    """
    recreates = any(
        doc["kind"] == "Deployment"
        and (doc["spec"].get("strategy") or {}).get("type") == "Recreate"
        for doc in _role_docs(role)
    )
    return recreates and bool(_rendered_pvc_claims(role))


def _claim_name_refs(role: Path) -> set[str]:
    """Claim names the workloads of `role` mount, another role's claims included."""
    return {name for doc in _role_docs(role) for name in find_claim_name_refs(doc)}

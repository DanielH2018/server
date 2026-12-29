"""What makes a k8s role eligible for Renovate's automerge, derived from the role sources.

The logic is what the guards agree on. A change here moves every one of them at once.

  * _autodeploy.py — the roles, the denylist, the two gate readers and `_auto_deployable`
    (test_k8s_autodeploy_rollout_gates.py and test_k8s_autodeploy_batch_gates.py)
  * _autodeploy_claims.py — each role's rendered documents, and PVC and claim accounting
    (test_k8s_autodeploy_guard.py)
"""

from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import is_leftover_dir, k8s_autodeploy_denylist, role_defaults
from _helpers import REPO

_REPO = REPO
_K8S_ROLES = _REPO / "k8s/roles"
# The role names `_roles` skips. The invariant: no role in _SHARED may pin an `_image:` var,
# because that makes a role Renovate-visible and therefore auto-deployable.
_SHARED = {"manifests"}


def _denylist() -> set[str]:
    """The denylist as `k8s_autodeploy_counts.py --denylist` prints it."""
    return set(k8s_autodeploy_denylist())


def _roles() -> list[Path]:
    """Every deployable role directory under k8s/roles/, shared roles excluded.

    `is_leftover_dir` skips `__pycache__`-only debris from a removed role. Without it these
    guards fail naming a "role" that no longer exists in git.
    """
    return sorted(
        p
        for p in _K8S_ROLES.iterdir()
        if p.is_dir() and p.name not in _SHARED and not is_leftover_dir(str(p))
    )


def unprobed_workloads(docs: list[dict]) -> list[str]:
    """Each Deployment or DaemonSet in `docs` with no container declaring a readinessProbe.

    A DaemonSet is judged too, or a DaemonSet role would hold no workload here and pass
    unchecked. Each workload is judged alone, so a probe on one excuses no other.
    """
    return [
        doc["metadata"]["name"]
        for doc in docs
        if doc["kind"] in ("Deployment", "DaemonSet")
        and not any(
            "readinessProbe" in container
            for container in doc["spec"]["template"]["spec"]["containers"]
        )
    ]


def batch_workloads(docs: list[dict]) -> list[str]:
    """The name of each Job and CronJob in `docs`.

    A rollout check watches neither, so they need their own offender set.
    """
    return [
        doc["metadata"]["name"] for doc in docs if doc["kind"] in ("Job", "CronJob")
    ]


def flux_gated_names(role: Path) -> set[str]:
    """The CronJobs the role directory `role` gates through `flux_cronjob_gates`.

    A CronJob has no rollout and nothing runs it at deploy time, so this is the only credit a
    CronJob gets. The renderer copies each CronJob the role names there into a gate Job in
    `<tag>-verify`, which Flux runs once per role revision
    (`scripts/renderer/renderer_lib/cronjob_gate.py`).
    """
    found, _problems = role_defaults([role.name], roles=role.parent)
    own = found.get(role.name)
    return set(own.cronjob_gates) if own else set()


def _role_defaults(role: Path) -> dict:
    """`role`'s defaults/main.yml as a plain dict, or `{}` if it has none."""
    defaults = role / "defaults/main.yml"
    if not defaults.is_file():
        return {}
    return as_object(
        yaml_fast.safe_load(defaults.read_text()) or {}, "defaults/main.yml"
    )


def _auto_deployable(role: Path) -> bool:
    """Whether the role's own declaration allows auto-deploy. One that declares nothing does not."""
    return bool(_role_defaults(role).get("k8s_autodeploy"))

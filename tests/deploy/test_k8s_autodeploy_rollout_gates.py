"""An auto-deployable role's rollout proves its pods are up.

Flux waits on every workload of a tag, because each Kustomization renders `wait: true`. A
Deployment with no readinessProbe reads Ready the moment its pod is Running, which proves the
image exists and nothing else.
"""

from _autodeploy import (
    _K8S_ROLES,
    _auto_deployable,
    _roles,
    unprobed_workloads,
)
from _autodeploy_claims import _role_docs
from _k8s_render import rendered_docs


def _workload(kind: str, name: str, **container: object) -> dict:
    spec = {"template": {"spec": {"containers": [{"name": name, **container}]}}}
    return {"kind": kind, "metadata": {"name": name}, "spec": spec}


def test_the_render_reaches_every_auto_deployable_role() -> None:
    """A role the render skips holds no document, so the gates below would pass it unseen."""
    rendered = {role for role, _template, _doc in rendered_docs()}
    assert {"pihole", "n8n"} <= rendered
    auto = {role.name for role in _roles() if _auto_deployable(role)}
    assert sorted(auto - rendered) == [], "auto-deployable roles the render skips"


def test_auto_deployable_roles_declare_a_readiness_probe() -> None:
    offenders = []
    for role in _roles():
        if not _auto_deployable(role):
            continue
        if missing := unprobed_workloads(_role_docs(role)):
            offenders.append(
                f"{role.name}: {', '.join(missing)} has no readinessProbe — "
                f"it reads Ready on Running"
            )
    assert not offenders, (
        "Auto-deployable role(s) whose rollout gate proves nothing — give the workload(s) a "
        "readinessProbe, or set k8s_autodeploy: false with a k8s_autodeploy_reason in the "
        "role's own defaults/main.yml (the denylist is derived from that declaration):\n"
        + "\n".join(offenders)
    )


def test_readiness_probe_check_covers_every_workload() -> None:
    """A probe on the primary Deployment excuses neither a second Deployment nor a DaemonSet."""
    docs = [
        _workload("Deployment", "widget", readinessProbe={}),
        _workload("Deployment", "widget-cache"),
        _workload("DaemonSet", "widget-agent"),
    ]
    assert unprobed_workloads(docs) == ["widget-cache", "widget-agent"]


def test_the_probe_check_reads_both_of_piholes_deployments() -> None:
    """The named member: pihole builds both Deployments through one builder helper."""
    docs = _role_docs(_K8S_ROLES / "pihole")
    assert len([doc for doc in docs if doc["kind"] == "Deployment"]) >= 2

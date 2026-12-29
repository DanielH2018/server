"""Crediting a batch workload as gated: which `flux_cronjob_gates` entry counts.

A rollout check watches no Job or CronJob, so a role that renders one must carry its own
completion gate. Crediting a gate that does not run is the fail-open direction.

This file holds the `flux_cronjob_gates` credit and the tree-wide assertion.
"""

from _autodeploy import (
    _K8S_ROLES,
    _auto_deployable,
    _roles,
    batch_workloads,
    flux_gated_names,
)
from _autodeploy_claims import _role_docs


def test_batch_workloads_names_every_job_and_cronjob() -> None:
    docs = [
        {"kind": "Job", "metadata": {"name": "widget-pull"}},
        {"kind": "Service", "metadata": {"name": "widget"}},
        {"kind": "CronJob", "metadata": {"name": "widget-export"}},
    ]
    assert batch_workloads(docs) == ["widget-pull", "widget-export"]


def test_auto_deployable_roles_gate_every_batch_workload_they_render() -> None:
    """An auto-deployable role must wait on every Job/CronJob it renders.

    Without this, a batch-only role auto-deploys with no gate at all: `rollout status` has
    no Deployment to watch, and a bad image is reported as a successful deploy.
    """
    offenders = []
    for role in _roles():
        if not _auto_deployable(role):
            continue
        gated = flux_gated_names(role)
        offenders += [
            f"{role.name} renders {name}"
            for name in batch_workloads(_role_docs(role))
            if name not in gated
        ]
    assert not offenders, (
        "Auto-deployable role(s) rendering an ungated batch workload. Name the CronJob in "
        "`flux_cronjob_gates` (docs/deploy/flux-deploy-plane.md). Or set "
        "k8s_autodeploy: false with a k8s_autodeploy_reason:\n  "
        + "\n  ".join(offenders)
    )


def test_n8n_export_is_gated_by_its_flux_gate() -> None:
    """The named member: its CronJob is credited through `flux_cronjob_gates`."""
    role = _K8S_ROLES / "n8n"
    assert "n8n-export" in batch_workloads(_role_docs(role))
    assert flux_gated_names(role) == {"n8n-export"}

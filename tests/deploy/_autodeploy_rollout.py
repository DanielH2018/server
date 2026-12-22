"""Does each Deployment or DaemonSet a role renders prove it is up before Flux reads it Ready.

Consumed by `test_k8s_autodeploy_rollout_gates.py`.
"""

from pathlib import Path

from _autodeploy import _deployment_templates, _template_texts


def _deployments_missing_readiness_probe(role: Path) -> list[str]:
    """Rendered Deployment template names with no readinessProbe.

    Checks every rendered Deployment individually. An `any()` across the role's templates would
    let a probe on one Deployment satisfy the whole role and a probe-less second one pass
    unchecked.
    """
    texts = _template_texts(role)
    return [
        name
        for name in _deployment_templates(role)
        if "readinessProbe" not in texts[name]
    ]

"""An auto-deployable role's rollout proves its pods are up.

Flux waits on every workload of a tag, because each Kustomization renders `wait: true`. A
Deployment with no readinessProbe reads Ready the moment its pod is Running, which proves the
image exists and nothing else.
"""

from _autodeploy import (
    _auto_deployable,
    _deployment_templates,
    _rendered_roles,
    _roles,
)
from _autodeploy_rollout import _deployments_missing_readiness_probe


def test_the_render_reaches_every_auto_deployable_role() -> None:
    """The shape guards read renders, and `_k8s_render` skips caller-rendered roles.

    `_template_texts` falls back to template source for a role the render does not reach, so
    a guard over an auto-deployable role outside the render would judge source text again.
    pihole is the member that must be reached: it names both Deployments through a macro
    argument, which only a render resolves.
    """
    rendered = _rendered_roles()
    assert "pihole" in rendered
    auto = {role.name for role in _roles() if _auto_deployable(role)}
    assert sorted(auto - set(rendered)) == [], "auto-deployable roles the render skips"


def test_auto_deployable_roles_declare_a_readiness_probe() -> None:
    offenders = []
    for role in _roles():
        if not _auto_deployable(role):
            continue
        missing = _deployments_missing_readiness_probe(role)
        if missing:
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


def test_readiness_probe_check_covers_every_deployment(widget_role) -> None:
    """A probe on the primary Deployment doesn't excuse a probe-less second one.

    An `any()` check would read this role as compliant — the primary has a probe, and
    `any()` stops looking once one template has one. Checking each template individually is
    what catches the second.
    """
    role = widget_role(
        templates={},
    )
    (role / "templates" / "deployment.yaml.j2").write_text(
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        "  name: widget\n"
        "spec:\n"
        "  template:\n"
        "    spec:\n"
        "      containers:\n"
        "        - readinessProbe:\n"
        "            httpGet:\n"
        "              path: /\n"
    )
    (role / "templates" / "deployment-cache.yaml.j2").write_text(
        "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: widget-cache\n"
    )
    assert _deployments_missing_readiness_probe(role) == ["deployment-cache.yaml.j2"]


def test_the_workload_matcher_sees_daemonsets(widget_role) -> None:
    """A DaemonSet-rendering role must be visible to the shape guards.

    Matching only `kind: Deployment` would make a DaemonSet role render zero workloads and pass
    every shape guard unchecked.
    """
    role = widget_role(
        templates={
            "daemonset.yaml.j2": "apiVersion: apps/v1\nkind: DaemonSet\nmetadata:\n  name: widget\n"
        },
    )
    assert _deployment_templates(role) == ["daemonset.yaml.j2"]

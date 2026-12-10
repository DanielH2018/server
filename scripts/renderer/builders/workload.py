"""The pod and container shapes every long-running workload shares.

Each function returns the fields of one shape, and a builder spreads them into the object it
writes. `k8s/templates/workload-shell.yml.j2`, `security-context.yml.j2` and
`container-resources.yml.j2` hold the same shapes for the roles that still render templates.
`scripts/renderer/tests/builder/test_builder_shapes_match_templates.py` holds each function
to its template.
"""

from renderer.builders.role import Manifest


def spec_shell(strategy: str) -> Manifest:
    """The Deployment `spec` fields every Deployment carries.

    Args:
        strategy: `Recreate` or `RollingUpdate`. It has no default, because `Recreate` is a
            gap on every deploy and `RollingUpdate` runs two pods against one volume.
    """
    # Rollbacks are `git revert` and a deploy, so a deeper ReplicaSet history buys nothing.
    return {"revisionHistoryLimit": 3, "strategy": {"type": strategy}}


def pod_shell(
    priority_class: str,
    run_as_user: int | None = None,
    run_as_group: int | None = None,
    fs_group: int | None = None,
) -> Manifest:
    """The pod `spec` fields every long-running pod carries, for a pod with no ServiceAccount.

    Args:
        priority_class: A homelab tier of cluster-base's PriorityClasses. It has no default,
            because an omitted class is priority 0, below `homelab-best-effort`.
        run_as_user: The pod-level `runAsUser`. A key not given is omitted, never defaulted.
        run_as_group: The pod-level `runAsGroup`.
        fs_group: The pod-level `fsGroup`, written with `fsGroupChangePolicy:
            OnRootMismatch` so the kubelet skips the recursive chown of a volume whose root
            already carries the group.
    """
    security: Manifest = {}
    if run_as_user is not None:
        security["runAsUser"] = run_as_user
    if run_as_group is not None:
        security["runAsGroup"] = run_as_group
    if fs_group is not None:
        security["fsGroup"] = fs_group
        security["fsGroupChangePolicy"] = "OnRootMismatch"
    return {
        # Service-link env vars collide with an app that reads `<NAME>_*` as configuration.
        "enableServiceLinks": False,
        "priorityClassName": priority_class,
        # The pod runs as the namespace's `default` account and never uses its token.
        "automountServiceAccountToken": False,
        **({"securityContext": security} if security else {}),
    }


def hardened_security_context(non_root: bool = False) -> Manifest:
    """A container `securityContext` with a read-only root and every capability dropped.

    Args:
        non_root: Write `runAsNonRoot: true`. Left false the key is omitted, because an
            absent key and an explicit false are different admission outcomes.
    """
    return {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        **({"runAsNonRoot": True} if non_root else {}),
        "capabilities": {"drop": ["ALL"]},
    }


def container_resources(
    cpu_limit: object, mem_limit: object, cpu_request: object, mem_request: object
) -> Manifest:
    """A container's `resources`, each quantity written as a string.

    Limits and requests go together: a request with no limit takes the namespace default,
    and admission refuses the pod when the request is the higher of the two.
    """
    return {
        "limits": {"cpu": str(cpu_limit), "memory": str(mem_limit)},
        "requests": {"cpu": str(cpu_request), "memory": str(mem_request)},
    }

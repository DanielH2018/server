"""The pod and container shapes every long-running workload shares.

Each function returns the fields of one shape, and a builder spreads them into the object it
writes. `k8s/templates/workload-shell.yml.j2`, `security-context.yml.j2`,
`container-resources.yml.j2`, `pod-affinity.yml.j2` and `lsio-env.yml.j2` hold the same
shapes for the roles that still render templates.
`scripts/renderer/tests/builder/test_builder_shapes_match_templates.py` holds each function
to its template.
"""

import re
from collections.abc import Sequence

from renderer.builders.role import Context, Manifest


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
    service_account: str | None = None,
    automount: bool | None = None,
    run_as_user: int | None = None,
    run_as_group: int | None = None,
    fs_group: int | None = None,
    non_root: bool = False,
) -> Manifest:
    """The pod `spec` fields every long-running pod carries.

    Args:
        priority_class: A homelab tier of cluster-base's PriorityClasses. It has no default,
            because an omitted class is priority 0, below `homelab-best-effort`.
        service_account: The pod's ServiceAccount. None runs the pod as the namespace's
            `default` account with no token mounted.
        automount: The pod's `automountServiceAccountToken`, for a pod with a
            `service_account`. None leaves the key to the account's own setting.
        run_as_user: The pod-level `runAsUser`. A key not given is omitted, never defaulted.
        run_as_group: The pod-level `runAsGroup`.
        fs_group: The pod-level `fsGroup`, written with `fsGroupChangePolicy:
            OnRootMismatch` so the kubelet skips the recursive chown of a volume whose root
            already carries the group.
        non_root: Write the pod-level `runAsNonRoot: true`.
    """
    security: Manifest = {}
    if non_root:
        security["runAsNonRoot"] = True
    if run_as_user is not None:
        security["runAsUser"] = run_as_user
    if run_as_group is not None:
        security["runAsGroup"] = run_as_group
    if fs_group is not None:
        security["fsGroup"] = fs_group
        security["fsGroupChangePolicy"] = "OnRootMismatch"
    token: Manifest = {}
    if automount is not None:
        token["automountServiceAccountToken"] = automount
    elif service_account is None:
        token["automountServiceAccountToken"] = False
    return {
        # Service-link env vars collide with an app that reads `<NAME>_*` as configuration.
        "enableServiceLinks": False,
        "priorityClassName": priority_class,
        **({"serviceAccountName": service_account} if service_account else {}),
        **token,
        **({"securityContext": security} if security else {}),
    }


def hardened_security_context(
    writable_root: str | None = None,
    non_root: bool = False,
    run_as_user: int | None = None,
    run_as_group: int | None = None,
    add: Sequence[str] = (),
) -> Manifest:
    """A container `securityContext` with every capability dropped and no escalation.

    A key not asked for is omitted, never defaulted: an absent `runAsNonRoot` and an explicit
    false are different admission outcomes.

    Args:
        writable_root: Why the container needs a writable root filesystem, as a phrase of
            two or more words. None writes `readOnlyRootFilesystem: true`.
        non_root: Write `runAsNonRoot: true`.
        run_as_user: The container's `runAsUser`. Never 0: a root container writes its
            block out in full, beside the reason it reaches for root.
        run_as_group: The container's `runAsGroup`.
        add: The capabilities the container gets back after the drop.

    Raises:
        ValueError: `writable_root` is not a phrase, or `run_as_user` is 0.
    """
    if writable_root is not None and not re.search("[a-z]+ [a-z]", writable_root):
        raise ValueError("writable_root takes the reason, as two or more words")
    if run_as_user == 0:
        raise ValueError("a root container writes its securityContext out in full")
    return {
        "allowPrivilegeEscalation": False,
        **({"readOnlyRootFilesystem": True} if writable_root is None else {}),
        **({"runAsNonRoot": True} if non_root else {}),
        **({"runAsUser": run_as_user} if run_as_user is not None else {}),
        **({"runAsGroup": run_as_group} if run_as_group is not None else {}),
        "capabilities": {**({"add": list(add)} if add else {}), "drop": ["ALL"]},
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


def node_affinity_preference(hostname: str) -> Manifest:
    """The pod `affinity` that prefers the node `hostname` and still schedules without it.

    A preference, not a `nodeSelector`: the pod moves to another node while `hostname` is
    down.
    """
    return {
        "affinity": {
            "nodeAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 100,
                        "preference": {
                            "matchExpressions": [
                                {
                                    "key": "kubernetes.io/hostname",
                                    "operator": "In",
                                    "values": [hostname],
                                }
                            ]
                        },
                    }
                ]
            }
        }
    }


def node_affinity_required(hostname: str) -> Manifest:
    """The pod `affinity` that pins a pod to the node `hostname`.

    A cordoned or full node leaves the pod unschedulable. A pre-pull Job copies the block,
    so it pulls the image onto the node the pod runs on.
    """
    expression = {
        "key": "kubernetes.io/hostname",
        "operator": "In",
        "values": [hostname],
    }
    return {
        "affinity": {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [{"matchExpressions": [expression]}]
                }
            }
        }
    }


def lsio_env(ctx: Context) -> list[Manifest]:
    """The `PUID`, `PGID` and `TZ` env every linuxserver.io image reads, from the estate."""
    return [
        {"name": "PUID", "value": str(ctx["puid"])},
        {"name": "PGID", "value": str(ctx["pgid"])},
        {"name": "TZ", "value": ctx["tz"]},
    ]


def secret_env(name: str, secret: str, key: str) -> Manifest:
    """The env entry `name`, read from `key` of the Secret `secret`.

    The pod spec then carries a reference, so `kubectl describe pod` never shows the value.
    """
    return {"name": name, "valueFrom": {"secretKeyRef": {"name": secret, "key": key}}}

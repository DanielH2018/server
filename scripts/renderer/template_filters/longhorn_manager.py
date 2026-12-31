"""Chooses this node's ready longhorn-manager pod, the Longhorn API's address.

A process in a node's host netns reaches the Longhorn HTTP API only through that node's own
longhorn-manager pod; the `longhorn-backend` ClusterIP load-balances across nodes and fails
whenever it picks the other one. `scripts/backup/volume_revert.py` resolves the local pod here
to attach, revert and detach.

The rule: on this node, phase `Running`, and every container ready. A pod reporting no
`containerStatuses` is NOT ready, because its containers have not started.
"""


def ready_manager_ip(pods: list, node: str) -> str:
    """The podIP of the first ready longhorn-manager pod on `node`, or "" when there is none.

    Args:
        pods: The `.items` of `kubectl get pods -l app=longhorn-manager -o json`.
        node: The node name, `ansible_hostname` or `hostname`.

    Returns:
        The first match in list order. A terminating pod's object can outlive its container for
        the grace period, so a list taken mid-eviction can carry two pods for one node; the
        readiness check drops the terminating one once its container stops.
    """
    for pod in pods or []:
        spec = pod.get("spec") or {}
        status = pod.get("status") or {}
        if spec.get("nodeName") != node or status.get("phase") != "Running":
            continue
        statuses = status.get("containerStatuses") or []
        if statuses and all(cs.get("ready") for cs in statuses):
            return status.get("podIP") or ""
    return ""

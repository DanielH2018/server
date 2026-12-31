"""Whether a NetworkPolicy may admit a caller on a port, read fail-closed from its rules.

A row of netpol-baseline's verify table proves that a fence refuses the Job's pod, so no policy
that selects the target may admit that pod.
"""

from collections.abc import Collection, Mapping

NAMESPACE_LABEL = "kubernetes.io/metadata.name"


def matches(selector: Mapping, labels: Mapping[str, str]) -> bool:
    """Whether a label selector matches `labels`; an empty selector matches everything.

    Raises:
        ValueError: An expression has an operator Kubernetes does not define.
    """
    if any(labels.get(k) != v for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for expr in selector.get("matchExpressions") or []:
        key, operator, values = expr["key"], expr["operator"], expr.get("values") or []
        held = {
            "In": key in labels and labels[key] in values,
            "NotIn": key not in labels or labels[key] not in values,
            "Exists": key in labels,
            "DoesNotExist": key not in labels,
        }
        if operator not in held:
            raise ValueError(f"unknown selector operator {operator!r}")
        if not held[operator]:
            return False
    return True


def may_admit(
    policy: Mapping,
    port: int,
    namespace: str,
    labels: Mapping[str, str],
    node_addresses: Collection[str],
) -> bool:
    """Whether `policy` may admit a pod on `port`, failing closed.

    A rule with no `from` admits everybody, and one with no `ports` opens every port. A named
    port counts as a match. An `ipBlock` counts as admitting unless it is one of
    `node_addresses`, because the pod range holds every pod.

    Args:
        policy: A parsed NetworkPolicy that selects the target.
        port: The target's pod port.
        namespace: The caller's namespace.
        labels: The caller's pod labels.
        node_addresses: Addresses that belong to a node and so to no pod, without a prefix.
    """

    def admits_peer(peer: Mapping) -> bool:
        if "ipBlock" in peer:
            address, _, prefix = peer["ipBlock"]["cidr"].partition("/")
            return prefix != "32" or address not in node_addresses
        if "namespaceSelector" in peer:
            inside = matches(peer["namespaceSelector"], {NAMESPACE_LABEL: namespace})
        else:
            inside = policy["metadata"]["namespace"] == namespace
        return inside and matches(peer.get("podSelector") or {}, labels)

    def opens(rule: Mapping) -> bool:
        ports = [entry.get("port") for entry in rule.get("ports") or []]
        return not ports or any(p == port or not isinstance(p, int) for p in ports)

    return any(
        opens(rule)
        and (not rule.get("from") or any(admits_peer(peer) for peer in rule["from"]))
        for rule in policy["spec"].get("ingress") or []
    )

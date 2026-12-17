"""Which ports a NetworkPolicy may open to a pod, read fail-closed from its ingress peers.

A verify Job that proves a fence refuses it needs the fence not to admit the Job's own pod. The
headlamp, n8n and prowlarr verify tests assert that with `may_admit_on`.
"""


def _may_admit(peer: dict, label: str) -> bool:
    """Whether `peer` may admit a pod labelled `app: <label>`, failing closed.

    The only peer that provably excludes the pod is a `podSelector` whose `matchLabels` name
    another `app`, with no `matchExpressions`. An empty selector, an `ipBlock` (the pod CIDR
    holds every pod) and a `matchExpressions` selector all count as admitting.
    """
    selector = peer.get("podSelector")
    if selector is None or selector.get("matchExpressions"):
        return True
    app = (selector.get("matchLabels") or {}).get("app")
    return app is None or app == label


def may_admit_on(policy: dict, label: str) -> list[int]:
    """The ports on which `policy` may admit a pod labelled `app: <label>`, failing closed.

    Args:
        policy: A parsed NetworkPolicy manifest.
        label: The `app` label of the pod in question.
    """
    return [
        int(port["port"])
        for rule in policy["spec"]["ingress"]
        if "from" not in rule or any(_may_admit(peer, label) for peer in rule["from"])
        for port in rule["ports"]
    ]

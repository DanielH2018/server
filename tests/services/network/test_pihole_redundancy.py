"""LAN DNS survives a Pi-hole deploy only while two instances serve it, each on its own data.

A deploy that breaks one of these succeeds, and DNS goes down anyway. The order of the two rolls
is Kustomization order, which k8s/roles/pihole/tests/test_pihole_gravity.py checks, and
test_pihole_sibling_guard.py there checks the web Services' pins.
"""

from _k8s_render import rendered_role_docs


INSTANCES = {"pihole", "pihole-2"}
CLAIM_BY_INSTANCE = {"pihole": "pihole-etc", "pihole-2": "pihole-etc-2"}


def _pihole_deployments() -> dict[str, dict]:
    return {
        doc["metadata"]["name"]: doc
        for _role, _tpl, doc in rendered_role_docs("pihole")
        if doc.get("kind") == "Deployment"
    }


def test_two_instances_are_rendered():
    # fact: k8s/roles/pihole/CLAUDE.md#pihole — LAN DNS resolver, running two instances
    assert set(_pihole_deployments()) == INSTANCES


def test_both_instances_are_selected_by_the_dns_service():
    """The DNS Service fronts both pods because both carry `app: pihole`, its only selector.

    The web Service also pins to `instance: pihole`, so it does not select pihole-2.
    """
    # fact: k8s/roles/pihole-exporter/CLAUDE.md#Both instances, and why that is the whole point
    dns_selector = next(
        doc["spec"]["selector"]
        for _role, _tpl, doc in rendered_role_docs("pihole")
        if doc.get("kind") == "Service" and doc["metadata"]["name"] == "pihole-dns"
    )
    for name, dep in _pihole_deployments().items():
        labels = dep["spec"]["template"]["metadata"]["labels"]
        assert all(labels.get(k) == v for k, v in dns_selector.items()), (
            f"{name} is not selected by pihole-dns — it would take no DNS traffic"
        )


def test_instances_do_not_share_a_volume():
    """Assert the claim each instance mounts, not just that the two differ — swapping the
    claim names (moving pihole onto pihole-etc-2) would also pass a uniqueness-only check
    and put the live instance on a blank volume."""
    # fact: k8s/roles/pihole/CLAUDE.md#At a glance
    claim_by_instance = {}
    for name, dep in _pihole_deployments().items():
        for vol in dep["spec"]["template"]["spec"].get("volumes", []):
            if "persistentVolumeClaim" in vol:
                claim_by_instance[name] = vol["persistentVolumeClaim"]["claimName"]
    assert claim_by_instance == CLAIM_BY_INSTANCE, (
        f"expected {CLAIM_BY_INSTANCE}, got {claim_by_instance} — a swap would put the live "
        f"instance on a blank volume"
    )


def test_both_instances_pin_to_the_announcing_node():
    nodes = {
        name: dep["spec"]["template"]["spec"]
        .get("nodeSelector", {})
        .get("kubernetes.io/hostname")
        for name, dep in _pihole_deployments().items()
    }
    assert set(nodes.values()) == {"daniel-box"}, (
        f"every VIP is announced from daniel-box only and the Service is "
        f"externalTrafficPolicy: Local, so a pod elsewhere receives nothing. Got {nodes}"
    )

"""metallb's own manifests: the two address pools and the L2Advertisement.

The controller and speaker are upstream's vendored file, which the renderer attaches beside
these with its patches.
"""

from renderer.builders.role import Context, Manifest

NAMESPACE = "metallb-system"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    # ORDER MATTERS: the validating webhook rejects overlapping pools, and `kubectl apply`
    # goes in file order, so homelab-pool must narrow FIRST or ingress-pool is denied.
    return {
        "metallb-pool.yaml": [
            pool("homelab-pool", ctx["k3s_metallb_pool"]),
            # autoAssign: false is what keeps ordinary Services off the ingress address.
            pool(
                "ingress-pool",
                f"{ctx['k3s_metallb_ingress_vip']}/32",
                auto_assign=False,
            ),
            l2_advertisement(ctx),
        ]
    }


def pool(name: str, addresses: str, *, auto_assign: bool = True) -> Manifest:
    """The IPAddressPool `name` over the one range `addresses`.

    Args:
        name: The pool's name.
        addresses: The pool's one range or CIDR.
        auto_assign: False writes `autoAssign: false`, so only a Service that asks for the
            pool by name gets an address from it.
    """
    return {
        "apiVersion": "metallb.io/v1beta1",
        "kind": "IPAddressPool",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            "addresses": [addresses],
            **({} if auto_assign else {"autoAssign": False}),
        },
    }


def l2_advertisement(ctx: Context) -> Manifest:
    """The announcement of both pools, from the primary node alone.

    When daniel-server's speaker wins the L2 election for `k3s_metallb_ingress_vip`, every
    Docker container on that host loses the cluster, because a Docker-bridge client cannot
    reach a VIP its own host announces (the hairpin class).

    PERMANENT (operator decision, design.md §10 #6): with ETP Local load-bearing for
    client-IP preservation and two asymmetric nodes, this pin and the VIP-backed workloads'
    daniel-box nodeSelectors are one unit. Never move either alone.

    THE FULL SET: traefik, pihole, mosquitto, valheim, wg-easy, and jellyfin. Jellyfin is
    the odd one out: the media-volume `local` PV's required nodeAffinity pins it here, not a
    nodeSelector of its own, so jellyfin-lan's VIP is safe only while that volume stays
    node-local.

    ANY NEW `type: LoadBalancer` SERVICE WITH externalTrafficPolicy: Local NEEDS A PIN HERE.
    The failure is silent: the pod reports healthy on the wrong node while its VIP drops
    every packet. `kubectl get svc -A | grep LoadBalancer` is the census.
    """
    return {
        "apiVersion": "metallb.io/v1beta1",
        "kind": "L2Advertisement",
        "metadata": {"name": "homelab-l2", "namespace": NAMESPACE},
        "spec": {
            "ipAddressPools": ["ingress-pool", "homelab-pool"],
            # DECIDED: `k8s_primary_node`, not the literal `daniel-box` it read until
            # 2026-08-27. The workload pins this must stay in step with are all that
            # variable already, and a literal here was the last way the two halves could
            # drift apart. It also lets a single-node staging cluster announce from its
            # own node instead of naming prod's.
            "nodeSelectors": [
                {"matchLabels": {"kubernetes.io/hostname": ctx["k8s_primary_node"]}}
            ],
        },
    }

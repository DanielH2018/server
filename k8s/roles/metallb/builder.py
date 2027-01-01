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

    With externalTrafficPolicy Local, a node delivers a VIP's traffic only to pods on that
    node, so the node that announces a VIP must also run the pods behind it. The speaker
    DaemonSet runs on that node alone (files/patches/speaker.yaml).

    PERMANENT (operator decision, design.md §10 #6): with ETP Local load-bearing for
    client-IP preservation and two asymmetric nodes, this pin and the VIP-backed workloads'
    daniel-box nodeSelectors are one unit. Never move either alone.

    THE FULL SET: traefik, pihole and jellyfin. Jellyfin is the odd one out: the
    media-volume `local` PV's required nodeAffinity pins it here, not a nodeSelector of its
    own, so jellyfin-lan's VIP is safe only while that volume stays node-local. valheim and
    wg-easy pin here too, for their hostPorts on this node's address.

    ANY NEW `type: LoadBalancer` SERVICE WITH externalTrafficPolicy: Local NEEDS A PIN HERE.
    The failure is silent: the pod reports healthy on the wrong node while its VIP drops
    every packet. `kubectl get svc -A | grep LoadBalancer` is the census.

    On a node with `k3s_node_wifi_standby_address`, the speaker answers on the wired link alone.
    It answers ARP itself, on every link that is up, so no kernel setting keeps it off the WiFi
    link. The kernel answers there while the wire is down (hosts/components/wifi-standby).
    """
    node = ctx["hosts"][ctx["k8s_primary_node"]]
    return {
        "apiVersion": "metallb.io/v1beta1",
        "kind": "L2Advertisement",
        "metadata": {"name": "homelab-l2", "namespace": NAMESPACE},
        "spec": {
            "ipAddressPools": ["ingress-pool", "homelab-pool"],
            # DECIDED: `k8s_primary_node`, not the literal `daniel-box` because the workload
            # pins this must stay in step with read the same variable.
            "nodeSelectors": [
                {"matchLabels": {"kubernetes.io/hostname": ctx["k8s_primary_node"]}}
            ],
            **(
                {"interfaces": [node["k3s_node_static_link"]]}
                if node.get("k3s_node_wifi_standby_address")
                else {}
            ),
        },
    }

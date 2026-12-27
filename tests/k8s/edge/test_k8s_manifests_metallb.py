"""MetalLB's two address pools.

The ingress VIP must be a single address that is never auto-assigned, and the general pool must
not contain it. A moved VIP fails silently, because every manifest stays valid.
"""

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import rendered_k8s_text
from _manifest_guards import ALL_VARS_VALUES


def _ip_to_int(addr: str) -> int:
    parts = [int(p) for p in addr.split(".")]
    return (parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]


def _pools() -> dict[str, dict]:
    docs: list[dict] = [
        as_object(d, "metallb-pool.yaml")
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("metallb", "metallb-pool.yaml")
        )
        if d
    ]
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "IPAddressPool"}


def test_ingress_pool_is_a_single_address_that_is_never_auto_assigned():
    """`autoAssign: false` is the whole reservation of the ingress address.

    Without it MetalLB hands the ingress address to whichever LoadBalancer Service asks first, and
    ingress moves — after that address is in DNS and in the router's port-forward.
    """
    ingress = _pools()["ingress-pool"]
    assert ingress["spec"]["autoAssign"] is False
    assert ingress["spec"]["addresses"] == [
        f"{ALL_VARS_VALUES['k3s_metallb_ingress_vip']}/32"
    ]


def test_general_pool_does_not_contain_the_ingress_vip():
    """A /32 reservation means nothing if the auto-assigning pool still covers the address."""
    start, end = _pools()["homelab-pool"]["spec"]["addresses"][0].split("-")
    vip = _ip_to_int(ALL_VARS_VALUES["k3s_metallb_ingress_vip"])
    assert not (_ip_to_int(start) <= vip <= _ip_to_int(end))

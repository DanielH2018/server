"""tft-assistant's dev-host fence admits daniel-box's host on the serve port, and nothing else.

`tft dev` on daniel-box reads the live page through the Service. The serve API checks nobody's
identity, so the grant must stay one host address on one port.

Run: uv run pytest tests/k8s/edge/test_tft_assistant_dev_host_netpol.py
"""

from lib import yaml_fast
from lib.json_types import as_object
from _manifest_guards import ALL_VARS_VALUES, K8S, _render, _role_context

# The order k8s/vars.yml lists the nodes' flannel.1 addresses in; the registry guard pins it.
DANIEL_BOX_FLANNEL = ALL_VARS_VALUES["k3s_flannel_node_ips"][0]


def test_the_policy_admits_daniel_box_alone_on_the_serve_port():
    rendered = _render(
        K8S / "netpol-baseline" / "templates" / "networkpolicy-tft-assistant.yaml.j2",
        **_role_context("netpol-baseline", domain="example.com"),
    )
    docs: list[dict] = [
        as_object(d, "networkpolicy-tft-assistant.yaml.j2")
        for d in yaml_fast.safe_load_all(rendered)
        if d
    ]
    (policy,) = docs

    assert policy["spec"]["podSelector"] == {"matchLabels": {"app": "tft-assistant"}}
    assert policy["spec"]["ingress"] == [
        {
            "from": [{"ipBlock": {"cidr": DANIEL_BOX_FLANNEL}}],
            "ports": [{"port": 8080, "protocol": "TCP"}],
        }
    ]
    assert DANIEL_BOX_FLANNEL == "10.42.0.0/32"

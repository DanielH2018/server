"""tft-assistant's dev-host fence admits daniel-box's host on the serve port, and nothing else.

`tft dev` on daniel-box reads the live page through the Service. The serve API checks nobody's
identity, so the grant must stay one host address on one port.

Run: uv run pytest tests/k8s/edge/test_tft_assistant_dev_host_netpol.py
"""

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import render_role_template
from _manifest_guards import ALL_VARS_VALUES
from renderer.builders.isolation import BuilderError

# The order k8s/vars.yml lists the nodes' flannel.1 addresses in; the registry guard pins it.
DANIEL_BOX_FLANNEL = ALL_VARS_VALUES["k3s_flannel_node_ips"][0]


def test_the_policy_admits_daniel_box_alone_on_the_serve_port():
    rendered = render_role_template(
        "netpol-baseline", "networkpolicy-tft-assistant.yaml", {"domain": "example.com"}
    )
    docs: list[dict] = [
        as_object(d, "networkpolicy-tft-assistant.yaml")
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


def test_an_empty_flannel_list_fails_the_render_naming_the_variable():
    """An empty `from` admits every source, so the fence refuses to render rather than open."""
    with pytest.raises(
        BuilderError, match=r"^ValueError: k3s_flannel_node_ips is empty"
    ):
        render_role_template(
            "netpol-baseline",
            "networkpolicy-tft-assistant.yaml",
            {"domain": "example.com", "k3s_flannel_node_ips": []},
        )

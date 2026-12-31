"""daniel-box and daniel-server admit the k3s traffic each receives from the other.

The two port lists differ by what only one side serves. The API server runs on daniel-box, so
only it admits 6443. Prometheus is pinned to daniel-box, so only daniel-server admits the 9100
scrape. A port missing from BOTH packages passes: only a live probe from the node that needs a
port can find that.

Run: uv run pytest hosts/tests/k3s/test_k3s_join_port_symmetry.py
"""

import dataclasses

import pytest
from _host_packages import package
from lib.estate import REPO_INVENTORY, host_vars
from lib.inventory_lists import host_vars_file
from lib.render_guard import copy_host_files
from renderer.renderer_lib import host as host_mode

NODE_RULES = ("k3s-join-", "k3s-agent-peer-")
STANDBY = "k3s_node_wifi_standby_address"
WIFI = "192.0.2.50"


def _ports(rules: list[dict], address: str) -> set[str]:
    """The `<port> proto <proto>` of each inter-node rule in `rules` that admits `address`."""
    source = f"allow from {address} to any port "
    return {
        rule["spec"].removeprefix(source)
        for rule in rules
        if rule["id"].startswith(NODE_RULES) and rule["spec"].startswith(source)
    }


def _join_ports(host: str, peer: str) -> set[str]:
    return _ports(package(host).ufw_rules, host_vars(peer)["server_ip"])


def _rules_with_standby(tmp_path, host: str, peer: str, address: str) -> list[dict]:
    """`host`'s inter-node rules while `peer` declares `address` for its WiFi link."""
    copied = copy_host_files(tmp_path / "hosts", REPO_INVENTORY.host_vars)
    file = host_vars_file(peer, copied)
    lines = [ln for ln in file.read_text().splitlines() if not ln.startswith(STANDBY)]
    file.write_text("\n".join([*lines, f'{STANDBY}: "{address}"', ""]))
    inventory = dataclasses.replace(REPO_INVENTORY, host_vars=copied)
    rules = host_mode.render_host(host, inventory=inventory).ufw_rules
    return [rule for rule in rules if rule["id"].startswith(NODE_RULES)]


def test_the_two_nodes_admit_each_other_on_the_same_ports_but_the_api_and_the_scrape():
    server = _join_ports("daniel-box", "daniel-server")
    agent = _join_ports("daniel-server", "daniel-box")
    assert server - agent == {"6443 proto tcp"}
    assert agent - server == {"9100 proto tcp"}


@pytest.mark.parametrize(
    ("host", "peer"),
    [("daniel-box", "daniel-server"), ("daniel-server", "daniel-box")],
)
def test_no_revert_deletes_a_join_rule(host, peer):
    address = host_vars(peer)["server_ip"]
    join = [
        rule
        for rule in package(host).ufw_rules
        if rule["id"].startswith(NODE_RULES) and f"from {address} " in rule["spec"]
    ]
    assert join
    assert all(rule["keep"] for rule in join)


@pytest.mark.parametrize(
    ("host", "peer"),
    [
        ("daniel-box", "daniel-server"),
        ("daniel-box", "daniel-pi5"),
        ("daniel-server", "daniel-box"),
        ("daniel-server", "daniel-pi5"),
        ("daniel-pi5", "daniel-box"),
        ("daniel-pi5", "daniel-server"),
    ],
)
def test_a_peers_wifi_address_is_admitted_only_while_it_is_set(tmp_path, host, peer):
    """Flannel masquerades pod traffic to a node's own address as the outgoing link's address."""
    wired = host_vars(peer)["server_ip"]
    on = _rules_with_standby(tmp_path / "on", host, peer, WIFI)
    off = _rules_with_standby(tmp_path / "off", host, peer, "")
    assert _ports(on, WIFI) == _ports(on, wired) != set()
    assert [rule for rule in on if WIFI not in rule["spec"]] == off


def test_daniel_pi5_admits_a_kubelet_scrape_from_either_metrics_server_node():
    for peer in ("daniel-box", "daniel-server"):
        assert "10250 proto tcp" in _join_ports("daniel-pi5", peer), peer

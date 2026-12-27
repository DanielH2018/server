"""daniel-box and daniel-server admit the same k3s traffic from each other.

Prometheus is one un-pinned replica that can move between the nodes, so a port open on one side
only takes a scrape target down after a reboot. A port missing from BOTH packages passes: only a
live probe from the node that needs a port can find that.

Run: uv run pytest hosts/tests/k3s/test_k3s_join_port_symmetry.py
"""

from _host_packages import package
from lib.estate import host_vars


def _join_ports(host: str, peer: str) -> set[str]:
    """The `<port> proto <proto>` of each k3s-join rule `host`'s package admits `peer` on."""
    source = f"allow from {host_vars(peer)['server_ip']} to any port "
    return {
        rule["spec"].removeprefix(source)
        for rule in package(host).ufw_rules
        if rule["id"].startswith("k3s-join-") and rule["spec"].startswith(source)
    }


def test_the_two_nodes_admit_each_other_on_the_same_ports_but_the_api():
    """Agents dial the server's API on 6443, and the server never dials theirs."""
    server = _join_ports("daniel-box", "daniel-server")
    agent = _join_ports("daniel-server", "daniel-box")
    assert server - agent == {"6443 proto tcp"}
    assert agent - server == set()

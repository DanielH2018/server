"""daniel-server ships the same last three `initial_setup` subjects as the Pi.

The components are host-neutral and `test_pi_firewall_and_maintenance.py` holds their content;
`test_shared_host_baseline.py` holds the timers, the scans and the reboot on every host. This
test holds what is specific to this host: reconcile adopts the two SSH rules while it leaves the
k3s agent's rules and the hand-added rule alone.

Run: uv run pytest hosts/lib/tests/host_baselines/test_server_firewall_and_maintenance.py
"""

import _host_packages
import pytest
from _reconcile_arms import live_unit
from test_pi_sshd_apt_and_tuning import seeded_pi
from test_pi_firewall_and_maintenance import LAN

from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode

HOST = "daniel-server"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package(HOST)


@pytest.fixture(scope="module")
def context() -> dict:
    return render_context(None, HOST, inventory=REPO_INVENTORY)


def test_reconcile_adopts_the_ssh_and_join_rules_and_leaves_the_hand_added_rule(
    package, tmp_path, context
):
    node = seeded_pi(package, tmp_path)
    node.state["host"] = HOST
    node.state["installed"][f"homelab-{HOST}"] = node.state["installed"].pop(
        "homelab-daniel-pi0"
    )
    node.state["users"] = {"claude": 900}
    # The package's filter restarts rsyslog, which the Pi fixture masks.
    live_unit(node, "rsyslog.service")
    lan = context["lan_subnet"]
    server = "10.0.0.215"
    wifi = context["hosts"]["daniel-box"]["k3s_node_wifi_standby_address"]
    pi5 = context["hosts"]["daniel-pi5"]["server_ip"]
    # The 45876 allow from the pod network has no writer in the repo; the k3s agent's five join
    # rules carry no comment.
    others = [
        ["allow from 10.42.0.0/16 to any port 45876", ""],
        [f"allow from {server} to any port 8472 proto udp", ""],
        [f"allow from {server} to any port 10250 proto tcp", ""],
        [f"allow from {server} to any port 9100 proto tcp", ""],
        [f"allow from {server} to any port 7946 proto tcp", ""],
        [f"allow from {server} to any port 7946 proto udp", ""],
    ]
    node.state["ufw"] = {
        "active": True,
        "rules": [[LAN.format(lan=lan), ""], others[0], ["limit 22/tcp", ""]]
        + others[1:],
        # The live defaults already match, so the arm must not reload the ruleset on a k3s node.
        "policy": {"incoming": "deny", "outgoing": "allow", "routed": "deny"},
        "fail": [],
    }

    for objects in package.libvirt.values():
        for declared in objects:
            xml = node.root / declared["path"].lstrip("/")
            xml.parent.mkdir(parents=True, exist_ok=True)
            xml.write_bytes(package.files[declared["path"]][0])

    result = node.run()

    assert result.returncode == 0, result.stderr
    join = [
        "k3s-join-vxlan",
        "k3s-join-kubelet",
        "k3s-join-node-exporter",
        "k3s-join-memberlist-tcp",
        "k3s-join-memberlist-udp",
    ]
    assert [tuple(r) for r in node.state["ufw"]["rules"]] == [
        (LAN.format(lan=lan), "homelab:keep:lan-ssh"),
        tuple(others[0]),
        ("limit 22/tcp", "homelab:keep:ssh-limit"),
    ] + [
        (rule[0], f"homelab:keep:{name}")
        for rule, name in zip(others[1:], join, strict=True)
    ] + [
        (
            f"allow from {pi5} to any port 8472 proto udp",
            "homelab:keep:k3s-agent-peer-vxlan",
        )
    ] + [
        (
            rule[0].replace(server, wifi),
            f"homelab:{name.replace('k3s-join-', 'k3s-join-wifi-')}",
        )
        for rule, name in zip(others[1:], join, strict=True)
    ]
    ufw = [c["argv"][1:] for c in node.calls("ufw")]
    assert not [a for a in ufw if a[:1] in (["--force"], ["default"], ["delete"])]

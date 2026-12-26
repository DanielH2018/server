"""The `wifi-standby` component as each k3s node's package installs it, switched on and off.

`k3s_node_wifi_standby_address` is the switch. The script's decisions are tested beside it, in
`hosts/components/wifi-standby/tests/test_wifi_standby.py`.

Run: uv run pytest hosts/lib/tests/components/test_wifi_standby_component.py
"""

import dataclasses
import ipaddress
import re

import pytest

from docs.fragment_readers import hosts_listing_component
from lib.estate import REPO_INVENTORY, Estate, host_vars, shared_vars
from lib.inventory_lists import host_vars_file
from lib.render_guard import copy_host_files
from renderer.renderer_lib import host as host_mode

SWITCH = "k3s_node_wifi_standby_address"
UNIT = "/usr/lib/systemd/system/homelab-wifi-standby.service"
TIMER = "homelab-wifi-standby.timer"
SYSCTL = "/etc/sysctl.d/90-homelab-wifi-standby.conf"
NODES = {"daniel-box": "wlp4s0", "daniel-server": "wlo1"}


def _render(tmp_path, host: str, address: str) -> host_mode.Package:
    """`host`'s package with the switch set to `address`."""
    copied = copy_host_files(tmp_path / "hosts", REPO_INVENTORY.host_vars)
    file = host_vars_file(host, copied)
    lines = [ln for ln in file.read_text().splitlines() if not ln.startswith(SWITCH)]
    file.write_text("\n".join([*lines, f'{SWITCH}: "{address}"', ""]))
    return host_mode.render_host(
        host, inventory=dataclasses.replace(REPO_INVENTORY, host_vars=copied)
    )


def _service_addresses(package: host_mode.Package) -> str:
    [found] = re.findall(
        r'^Environment="SERVICE_ADDRESSES=(.*)"$', package.files[UNIT][0].decode(), re.M
    )
    return found


def test_both_nodes_with_a_wifi_fallback_list_the_component():
    assert set(hosts_listing_component("wifi-standby")) == set(NODES)


@pytest.mark.parametrize("host", sorted(NODES))
def test_the_switch_arms_the_filter_on_the_wifi_link_and_the_timer(tmp_path, host):
    package = _render(tmp_path, host, "192.0.2.50")
    keys = [
        line
        for line in package.files[SYSCTL][0].decode().splitlines()
        if not line.startswith("#")
    ]
    assert keys == [f"net.ipv4.conf.{NODES[host]}.arp_filter=1"]
    assert package.activations[SYSCTL] == "sysctl"
    assert TIMER in package.enable_links()


@pytest.mark.parametrize("host", sorted(NODES))
def test_an_empty_switch_ships_nothing(tmp_path, host):
    package = _render(tmp_path, host, "")
    assert not [path for path in package.files if "wifi-standby" in path]
    assert TIMER not in package.enable_links()


def test_only_the_announcing_node_holds_the_metallb_addresses(tmp_path):
    shared = shared_vars()
    held = f"{shared['k3s_metallb_ingress_vip']} {shared['k3s_metallb_pool']}"
    for host, expected in (("daniel-box", held), ("daniel-server", "")):
        package = _render(tmp_path / host, host, "192.0.2.50")
        assert _service_addresses(package) == expected, host


def address_problems(address: str, shared: dict, taken: set[str]) -> list[str]:
    """What makes `address` unusable as a WiFi link's own LAN address."""
    ip = ipaddress.IPv4Address(address)
    first, last = map(ipaddress.IPv4Address, shared["k3s_metallb_pool"].split("-"))
    found = []
    if ip not in ipaddress.ip_network(shared["lan_subnet"]):
        found.append(f"{address} is not on the LAN")
    if first <= ip <= last or address == shared["k3s_metallb_ingress_vip"]:
        found.append(f"MetalLB may give {address} to a Service")
    if address in taken:
        found.append(f"{address} is a host's server_ip")
    return found


def test_each_standby_address_is_the_links_own():
    hosts = Estate().hosts()
    taken = {host_vars(h)["server_ip"] for h in hosts}
    in_use = [a for h in hosts if (a := host_vars(h).get(SWITCH))]
    assert len(in_use) == len(set(in_use))
    for address in in_use:
        assert address_problems(address, shared_vars(), taken) == []


def test_an_address_something_else_holds_is_flagged():
    shared = {
        "lan_subnet": "192.0.2.0/24",
        "k3s_metallb_ingress_vip": "192.0.2.40",
        "k3s_metallb_pool": "192.0.2.41-192.0.2.49",
    }
    assert address_problems("192.0.2.50", shared, set()) == []
    assert address_problems("192.0.2.49", shared, set())
    assert address_problems("192.0.2.40", shared, set())
    assert address_problems("192.0.2.15", shared, {"192.0.2.15"})
    assert address_problems("198.51.100.5", shared, set())

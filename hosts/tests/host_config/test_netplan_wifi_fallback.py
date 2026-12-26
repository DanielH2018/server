"""Guard: each k3s node joins the WiFi as a fallback uplink that loses to its pinned ethernet.

WHY THIS EXISTS. The fallback works only while its routes sit behind the pinned link's metric
100 and ahead of nothing else, and while boot does not wait for it. A metric at or below 100
would move the node's traffic onto WiFi with the cable in, and a missing `optional: true` would
hold k3s at boot until WiFi associates. Both fail with nothing visibly broken.

A node with `k3s_node_wifi_standby_address` states its own routes instead of taking a lease's. A
/32 to the router or an address with a prefix length of its own would then outrank or tie with the
wired LAN route while the cable is in.

The subject is the file each node's package installs: the k3s components'
`netplan-wifi-fallback.json.j2`, after homelab-secrets substitutes the SOPS values into it.
"""

import dataclasses
import types

import pytest

from lib.estate import REPO_INVENTORY, host_vars, shared_vars
from lib.inventory_lists import host_vars_file
from lib.render_guard import copy_host_files
from lib.json_types import as_object
from lib.repo_paths import REPO
from lib import yaml_fast
from renderer.renderer_lib import host as host_mode

_WIFI_TEMPLATE = (
    "/usr/lib/homelab/secret-templates/etc/netplan/80-homelab-wifi-fallback.yaml"
)
_NODES = ("daniel-box", "daniel-server")
# The pinned link's route metric, from netplan-static-address.yaml.j2.
_PINNED_METRIC = 100


def _installed_wifi_file(
    host: str, ssid: str, password: str, inventory=REPO_INVENTORY
) -> str:
    """The wifi file `host`'s package installs, through homelab-secrets' own substitution."""
    package = host_mode.render_host(host, inventory=inventory)
    script = REPO / "hosts" / "lib" / "homelab-secrets"
    secrets = types.ModuleType("homelab_secrets")
    exec(compile(script.read_text(), str(script), "exec"), secrets.__dict__)
    (output,) = [o for o in package.outputs if "wifi_password" in o["keys"]]
    return secrets.substitute(
        package.files[_WIFI_TEMPLATE][0].decode(),
        set(output["keys"]),
        {"wifi_ssid": ssid, "wifi_password": password},
        output.get("format"),
    )


def wifi_fallback_problems(text: str, link: str, ssid: str, password: str) -> list[str]:
    """What keeps the rendered netplan file from making `link` a lower-priority uplink."""
    netplan: dict = as_object(yaml_fast.safe_load(text) or {}, "netplan file")
    iface = netplan.get("network", {}).get("wifis", {}).get(link)
    if iface is None:
        return [f"no wifis entry for {link}"]
    problems = []
    if iface.get("optional") is not True:
        problems.append("optional is not true, so boot waits for WiFi")
    static = iface.get("dhcp4") is False
    if static:
        problems += _static_route_problems(iface)
    elif iface.get("dhcp4") is not True:
        problems.append("dhcp4 is not true")
    family = "dhcp6-overrides" if static else "dhcp4-overrides"
    metric = (iface.get(family) or {}).get("route-metric")
    if not isinstance(metric, int) or metric <= _PINNED_METRIC:
        problems.append(f"route-metric is {metric}, not above {_PINNED_METRIC}")
    for block in {family, "dhcp6-overrides", "ra-overrides"}:
        if (iface.get(block) or {}).get("use-dns") is not False:
            problems.append(f"{block} lets the lease add resolvers")
    if iface.get("access-points") != {ssid: {"password": password}}:
        problems.append("access-points do not carry the SOPS SSID and password")
    return problems


def _static_route_problems(iface: dict) -> list[str]:
    """What lets a statically addressed wifi link outrank the wire, or leaves it no way out."""
    problems = [
        f"{address} adds a LAN route at metric 0"
        for address in iface.get("addresses") or ["no address"]
        if not address.endswith("/32")
    ]
    routes = {r["to"]: r for r in iface.get("routes") or []}
    wanted = {shared_vars()["lan_subnet"], "default"}
    if set(routes) != wanted:
        problems.append(f"routes go to {sorted(routes)}, not {sorted(wanted)}")
    for to, route in sorted(routes.items()):
        if route.get("metric", 0) <= _PINNED_METRIC:
            problems.append(f"the route to {to} is at metric {route.get('metric', 0)}")
    return problems


def test_each_node_installs_a_fallback_behind_its_pin() -> None:
    # The sentinel carries the characters a JSON string must escape.
    ssid, password = "home: net", 'p"a#ss\\ word'
    for host in _NODES:
        link = host_vars(host).get("k3s_node_wifi_link")
        assert link, f"{host} sets no k3s_node_wifi_link"
        text = _installed_wifi_file(host, ssid, password)
        assert wifi_fallback_problems(text, link, ssid, password) == [], host


_FALLBACK = """
network:
  wifis:
    wlo1:
      dhcp4: true
      optional: true
      dhcp4-overrides: {route-metric: 600, use-dns: false}
      dhcp6-overrides: {use-dns: false}
      ra-overrides: {use-dns: false}
      access-points: {"home": {password: "pw"}}
"""


def test_a_fallback_behind_the_pin_is_clean() -> None:
    assert wifi_fallback_problems(_FALLBACK, "wlo1", "home", "pw") == []


def test_a_fallback_at_the_pins_metric_is_flagged() -> None:
    doc = _FALLBACK.replace("route-metric: 600", "route-metric: 100")
    assert wifi_fallback_problems(doc, "wlo1", "home", "pw") == [
        "route-metric is 100, not above 100"
    ]


def test_a_fallback_that_holds_boot_is_flagged() -> None:
    doc = _FALLBACK.replace("      optional: true\n", "")
    assert wifi_fallback_problems(doc, "wlo1", "home", "pw") == [
        "optional is not true, so boot waits for WiFi"
    ]


@pytest.mark.parametrize("host", _NODES)
def test_a_standby_address_replaces_the_lease_and_sends_from_server_ip(
    tmp_path, host
) -> None:
    copied = copy_host_files(tmp_path / "hosts", REPO_INVENTORY.host_vars)
    file = host_vars_file(host, copied)
    file.write_text(f"{file.read_text()}\nk3s_node_wifi_standby_address: 10.0.0.50\n")
    text = _installed_wifi_file(
        host, "home", "pw", dataclasses.replace(REPO_INVENTORY, host_vars=copied)
    )
    link = host_vars(host)["k3s_node_wifi_link"]
    assert wifi_fallback_problems(text, link, "home", "pw") == []
    netplan: dict = as_object(yaml_fast.safe_load(text), "netplan file")
    iface = netplan["network"]["wifis"][link]
    assert iface["addresses"] == ["10.0.0.50/32"]
    assert {r["from"] for r in iface["routes"]} == {host_vars(host)["server_ip"]}


_STATIC = """
network:
  wifis:
    wlo1:
      dhcp4: false
      optional: true
      addresses: ["10.0.0.50/32"]
      routes:
        - {to: 10.0.0.0/24, scope: link, metric: 600}
        - {to: default, via: 10.0.0.1, metric: 600}
      dhcp6: true
      dhcp6-overrides: {route-metric: 600, use-dns: false}
      ra-overrides: {use-dns: false}
      access-points: {"home": {password: "pw"}}
"""


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("10.0.0.50/32", "10.0.0.50/24", "10.0.0.50/24 adds a LAN route at metric 0"),
        (
            "to: 10.0.0.0/24,",
            "to: 10.0.0.1/32,",
            "routes go to ['10.0.0.1/32', 'default'], not ['10.0.0.0/24', 'default']",
        ),
        (
            "scope: link, metric: 600",
            "scope: link, metric: 100",
            "the route to 10.0.0.0/24 is at metric 100",
        ),
    ],
)
def test_a_static_link_that_outranks_the_wire_is_flagged(old, new, problem) -> None:
    assert wifi_fallback_problems(_STATIC, "wlo1", "home", "pw") == []
    doc = _STATIC.replace(old, new)
    assert wifi_fallback_problems(doc, "wlo1", "home", "pw") == [problem]

#!/usr/bin/python3 -I
"""Hold a node's WiFi link ready to take over from its wired link, and report what is not ready.

Shipped by hosts/components/wifi-standby, whose wifi-standby-check runs it once a minute as root.
One pass does three things:

1. It makes each of the node's service addresses local to the kernel, so the kernel answers ARP
   for them on the WiFi link under the same `arp_filter` rule as the node's own address. It
   releases an address that left the list.
2. It broadcasts a gratuitous ARP for every address out of the link that should carry it, the wired
   link while it has carrier and the WiFi link otherwise, so a device that holds the other link's
   hardware address learns the right one. It announces nothing while the kernel routes by another.
3. It prints each problem that would keep the WiFi link from taking over, and exits 1 on any.

The kernel moves the addresses between the links by itself. A pass that never runs costs a slower
move, not a failed one.

The environment names the subject: WIRED_LINK, WIFI_LINK, SERVER_IP, WIFI_ADDRESS, GATEWAY, and
SERVICE_ADDRESSES, a space-separated list of addresses and `first-last` ranges that may be empty.
"""

import argparse
import dataclasses
import ipaddress
import json
import os
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

ETH_P_ARP = 0x0806
REQUEST, REPLY = 1, 2
BROADCAST = b"\xff" * 6
# Marks this script's routes in `ip route show table local`; no other program here uses it.
ROUTE_PROTOCOL = "186"
PROBES = 3
PROBE_WAIT_S = 1.0
CONF = Path("/proc/sys/net/ipv4/conf")


@dataclasses.dataclass(frozen=True)
class Subject:
    """The node's two links and the addresses that move between them."""

    wired: str
    wifi: str
    server_ip: str
    wifi_address: str
    gateway: str
    service_addresses: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class State:
    """What one pass read. A link or gateway the kernel has no route for is None."""

    wired_carrier: bool
    arp_filter: bool
    skips_dead_wire: bool
    router_link: str | None
    wifi_gateway: str | None
    router_answers_on_wifi: bool


def expand(ranges: str) -> tuple[str, ...]:
    """Every address in a space-separated list of addresses and `first-last` ranges."""
    found: list[str] = []
    for item in ranges.split():
        first, _, last = item.partition("-")
        low, high = (int(ipaddress.IPv4Address(a)) for a in (first, last or first))
        if high < low:
            raise ValueError(f"the range {item} ends before it starts")
        found += [str(ipaddress.IPv4Address(n)) for n in range(low, high + 1)]
    return tuple(found)


def carrying_link(subject: Subject, wired_carrier: bool) -> str:
    """The link that should carry the node's addresses."""
    return subject.wired if wired_carrier else subject.wifi


def announce_link(
    subject: Subject, wired_carrier: bool, router_link: str | None
) -> str | None:
    """The link to announce over, or None while the kernel routes by another than it should."""
    expected = carrying_link(subject, wired_carrier)
    return expected if router_link == expected else None


def problems(subject: Subject, state: State) -> list[str]:
    """What would keep the WiFi link from being silent now or taking over later."""
    wired, wifi, gateway = subject.wired, subject.wifi, subject.gateway
    expected = carrying_link(subject, state.wired_carrier)
    found = []
    if not state.arp_filter:
        found.append(f"{wifi} answers ARP with the cable in: its arp_filter is not 1")
    if not state.skips_dead_wire:
        found.append(f"{wired} keeps its routes with no carrier")
    if state.router_link != expected:
        found.append(
            f"traffic to the router leaves by {state.router_link}, not {expected}"
        )
    if state.wifi_gateway != gateway:
        found.append(f"{wifi} has no default route through {gateway}")
    if not state.router_answers_on_wifi:
        found.append(f"the router {gateway} does not answer ARP over {wifi}")
    return found


def frame(op: int, sender: tuple[bytes, str], target: tuple[bytes, str]) -> bytes:
    """An ARP frame, broadcast whatever `target` names."""
    header = struct.pack("!HHBBH", 1, 0x0800, 6, 4, op)
    body = b"".join(mac + socket.inet_aton(ip) for mac, ip in (sender, target))
    return BROADCAST + sender[0] + struct.pack("!H", ETH_P_ARP) + header + body


def is_reply_from(data: bytes, ip: str) -> bool:
    """Whether `data` is an ARP reply that `ip` sent."""
    return (
        len(data) >= 42
        and struct.unpack("!H", data[20:22])[0] == REPLY
        and data[28:32] == socket.inet_aton(ip)
    )


def _arp_socket(link: str) -> socket.socket:
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ARP))
    sock.bind((link, ETH_P_ARP))
    return sock


def announce(link: str, addresses: tuple[str, ...]) -> None:
    """Broadcast one gratuitous ARP request per address out of `link`."""
    with _arp_socket(link) as sock:
        mac = sock.getsockname()[4]
        for ip in addresses:
            sock.send(frame(REQUEST, (mac, ip), (b"\0" * 6, ip)))


def answers(link: str, sender_ip: str, ip: str) -> bool:
    """Whether `ip` answers an ARP request sent out of `link`.

    The reply goes to the frame's own hardware address, so it returns over `link` whatever any
    device's ARP cache holds. The sender is the WiFi link's own address: naming server_ip here
    would teach the LAN the wrong hardware address for it.
    """
    try:
        with _arp_socket(link) as sock:
            request = frame(
                REQUEST, (sock.getsockname()[4], sender_ip), (b"\0" * 6, ip)
            )
            for _ in range(PROBES):
                sock.send(request)
                deadline = time.monotonic() + PROBE_WAIT_S
                while (left := deadline - time.monotonic()) > 0:
                    sock.settimeout(left)
                    try:
                        if is_reply_from(sock.recv(128), ip):
                            return True
                    except TimeoutError:
                        break
    except OSError as error:
        print(f"cannot send ARP over {link}: {error}", file=sys.stderr)
    return False


def _ip(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["ip", "-4", *args], text=True, capture_output=True, check=False
    )


def _route(*args: str) -> dict[str, str]:
    """The route the kernel picks for `ip route get <args>`, empty when it has none."""
    result = _ip("-json", "route", "get", *args)
    found = json.loads(result.stdout) if result.returncode == 0 else []
    return found[0] if found else {}


def _is_one(path: Path) -> bool:
    try:
        return path.read_text().strip() == "1"
    except OSError:
        # A missing link, or `carrier` on a link that is administratively down.
        return False


def _router_link(subject: Subject) -> str | None:
    return _route(subject.gateway, "from", subject.server_ip).get("dev")


def _wired_carrier(subject: Subject) -> bool:
    return _is_one(Path("/sys/class/net", subject.wired, "carrier"))


def read_state(subject: Subject) -> State:
    return State(
        wired_carrier=_wired_carrier(subject),
        arp_filter=_is_one(CONF / subject.wifi / "arp_filter"),
        skips_dead_wire=_is_one(CONF / subject.wired / "ignore_routes_with_linkdown"),
        router_link=_router_link(subject),
        # 192.0.2.1 is a documentation address, so only a default route can match it.
        wifi_gateway=_route(
            "192.0.2.1", "from", subject.server_ip, "oif", subject.wifi
        ).get("gateway"),
        router_answers_on_wifi=answers(
            subject.wifi, subject.wifi_address, subject.gateway
        ),
    )


def hold_routes(
    subject: Subject, ip: Callable[..., subprocess.CompletedProcess[str]] = _ip
) -> list[str]:
    """Make exactly the service addresses local, and return a problem for each the kernel refused."""
    refused = []
    held = ip("-json", "route", "show", "table", "local", "proto", ROUTE_PROTOCOL)
    for route in json.loads(held.stdout or "[]"):
        if route["dst"] not in subject.service_addresses:
            ip("route", "del", "local", route["dst"], "dev", "lo", "table", "local")
    for address in subject.service_addresses:
        # On `lo` rather than the wired link, whose routes networkd manages.
        result = ip(
            *("route", "replace", "local", address, "dev", "lo", "table", "local"),
            *("src", subject.server_ip, "proto", ROUTE_PROTOCOL),
        )
        if result.returncode != 0:
            refused.append(f"{address} is not local: {result.stderr.strip()}")
    return refused


def main() -> int:
    argparse.ArgumentParser(
        prog="wifi-standby",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    ).parse_args()
    subject = Subject(
        wired=os.environ["WIRED_LINK"],
        wifi=os.environ["WIFI_LINK"],
        server_ip=os.environ["SERVER_IP"],
        wifi_address=os.environ["WIFI_ADDRESS"],
        gateway=os.environ["GATEWAY"],
        service_addresses=expand(os.environ["SERVICE_ADDRESSES"]),
    )
    found = hold_routes(subject)
    # Before the probe in read_state, which can take seconds and outlast the link read here.
    link = announce_link(subject, _wired_carrier(subject), _router_link(subject))
    if link:
        try:
            announce(link, (subject.server_ip, *subject.service_addresses))
        except OSError as error:
            found.append(f"cannot announce over {link}: {error}")
    found += problems(subject, read_state(subject))
    for problem in found:
        print(problem, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

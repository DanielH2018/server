#!/usr/bin/python3 -I
"""Broadcast one Wake-on-LAN packet per hardware address on a LAN.

Shipped by homelab-daniel-pi0 (hosts/components/pi-power-wake), whose watch script runs it by path
once per wake. It is not Bash because /dev/udp cannot set SO_BROADCAST.
"""

import argparse
import ipaddress
import socket

DISCARD_PORT = 9


def packet(mac: str) -> bytes:
    """The wake payload: six 0xff bytes, then the address 16 times."""
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16


def send(subnet: str, macs: list[str], port: int = DISCARD_PORT) -> None:
    """Send each address's packet to the subnet's broadcast address."""
    broadcast = str(ipaddress.ip_network(subnet).broadcast_address)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for mac in macs:
            sock.sendto(packet(mac), (broadcast, port))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        prog="pi-wake-packet", description=(__doc__ or "").splitlines()[0]
    )
    parser.add_argument("subnet", help="the LAN, as 10.0.0.0/24")
    parser.add_argument("macs", nargs="+", metavar="mac")
    args = parser.parse_args()
    send(args.subnet, args.macs)

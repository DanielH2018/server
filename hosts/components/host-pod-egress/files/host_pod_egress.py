#!/usr/bin/python3 -I
"""Log each new entry of `table inet host_pod_egress`, and report whether the table is whole.

Shipped by hosts/components/host-pod-egress. host-pod-egress-check runs it, and so does
homelab-host-pod-egress.service when it stops.

The table's `seen` set empties at a reboot, so each entry is written to stderr once, which the
unit sends to syslog:

    reached user=<name> addr=<address> proto=<tcp|udp> port=<port>

`$STATE_DIRECTORY/logged` holds the lines already written. A user with no name is written as its
uid. It exits 1 when the table or one of its two rules is missing.
"""

import argparse
import fcntl
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

NFT = "/usr/sbin/nft"
TABLE = "inet host_pod_egress"
RULES = ("host-pod-egress record", "host-pod-egress refuse")
PROTOCOLS = {6: "tcp", 17: "udp"}


def user_name(uid: int | str) -> str:
    """The name of `uid`, which nft prints as a number or as a name."""
    if isinstance(uid, str):
        return uid
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def entries(objects: list[dict]) -> list[str]:
    """One log line per element of the `seen` set in `nft -j list table` output."""
    lines = []
    for listed in objects:
        for element in listed.get("set", {}).get("elem", []):
            element = element.get("elem", element)
            uid, address, protocol, port = element.get("val", element)["concat"]
            lines.append(
                f"reached user={user_name(uid)} addr={address} "
                f"proto={PROTOCOLS.get(protocol, protocol)} port={port}"
            )
    return sorted(set(lines))


def log_new(lines: list[str], state: Path) -> None:
    """Write each of `lines` that `state/logged` does not hold, then add it there."""
    with (state / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        logged = state / "logged"
        known = set(logged.read_text().splitlines()) if logged.exists() else set()
        new = [line for line in lines if line not in known]
        if not new:
            return
        for line in new:
            print(line, file=sys.stderr, flush=True)
        temporary = state / "logged.tmp"
        temporary.write_text("".join(f"{line}\n" for line in sorted(known | set(new))))
        temporary.replace(logged)


def main() -> int:
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()
    listing = subprocess.run(
        [NFT, "-j", "list", "table", *TABLE.split()], capture_output=True, text=True
    )
    if listing.returncode != 0:
        print(f"table {TABLE} is not loaded: {listing.stderr.strip()}", file=sys.stderr)
        return 1
    objects = json.loads(listing.stdout)["nftables"]
    log_new(entries(objects), Path(os.environ["STATE_DIRECTORY"]))
    loaded = {listed["rule"].get("comment") for listed in objects if "rule" in listed}
    missing = [rule for rule in RULES if rule not in loaded]
    for rule in missing:
        print(f"table {TABLE} has no rule `{rule}`", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())

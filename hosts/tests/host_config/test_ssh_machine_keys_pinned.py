"""Each node's machine key logs in only from that node's own address.

Unattended units on daniel-box and daniel-server log in to the other hosts as the operator's
user with a key on disk, so no agent prompt can guard it. The `from=` pin makes a copy taken off
the node useless anywhere else, a VPN client arriving through the Pi included.

Run: uv run pytest hosts/tests/host_config/test_ssh_machine_keys_pinned.py
"""

import re

from _host_packages import HOSTS, package
from lib.estate import host_vars

AUTHORIZED_KEYS = "/home/ubuntu/.ssh/authorized_keys"
# Where each node's key logs in today; a pin anywhere else would authorize it there.
LOGINS = {
    "daniel-box": {"daniel-server", "daniel-pi0", "daniel-pi5"},
    "daniel-server": {"daniel-box", "daniel-pi0"},
}


def machine_key_edits(host: str) -> dict[str, dict]:
    """The machine-key edits `host` ships, keyed by the node that owns each key."""
    edits = {}
    for edit in package(host).lines:
        if edit["path"] != AUTHORIZED_KEYS:
            continue
        for owner in LOGINS:
            if host_vars(owner)["ssh_machine_key"] in edit["line"]:
                edits[owner] = edit
    return edits


def test_each_key_is_pinned_to_its_owners_address_where_it_logs_in() -> None:
    shipped = {host: machine_key_edits(host) for host in HOSTS}
    for owner, targets in LOGINS.items():
        assert {h for h in HOSTS if owner in shipped[h]} == targets, owner
        key, ip = host_vars(owner)["ssh_machine_key"], host_vars(owner)["server_ip"]
        for host in targets:
            assert shipped[host][owner]["line"].startswith(f'from="{ip}" {key} ')


def test_the_regexp_adopts_the_unpinned_line_and_only_its_own_key() -> None:
    """A miss would append a second line and leave the old one unpinned."""
    edits = machine_key_edits("daniel-pi0")
    assert set(edits) == set(LOGINS)
    for owner, edit in edits.items():
        for other in LOGINS:
            unpinned = f"{host_vars(other)['ssh_machine_key']} ubuntu@{other}"
            assert bool(re.search(edit["regexp"], unpinned)) == (other == owner)

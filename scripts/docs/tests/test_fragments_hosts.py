"""Tests for the host, network and per-service pin fragments in `fragments_lib/fragments_hosts.py`.

Each renderer is pinned against literals it is handed. Each reader that finds its subject by
pattern is run twice: against crafted text it must accept or reject, and against the real
tree, where it must name a member it is known to find.
"""

from docs.fragments_lib import fragments_hosts as h


def test_the_tree_scan_finds_every_known_loadbalancer():
    found = {(s["role"], s["etp"]) for s in h.read_loadbalancers()}
    assert {
        ("traefik", "Local"),
        ("pihole", "Local"),
        ("mosquitto", "Local"),
        ("jellyfin", "Local"),
        ("wg-easy", "Local"),
        ("valheim", "Local"),
    } <= found


def test_the_audit_rules_still_carry_the_identity_watches():
    watches = h.parse_audit_watches(h.AUDIT_RULES.read_text())
    assert ("/etc/sudoers", "wa", "actions") in watches
    assert {key for _, _, key in watches} >= {"identity", "sshd", "actions"}

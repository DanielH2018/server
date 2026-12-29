"""Each reader in `fragments_lib/fragments_hosts.py` finds the live members it must."""

import pytest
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


def test_the_renovate_bounds_table_refuses_a_pins_file_that_lost_a_bound():
    with pytest.raises(AttributeError, match="max_prs"):
        h.render_renovate_bounds('{%- set model = "opus" -%}')

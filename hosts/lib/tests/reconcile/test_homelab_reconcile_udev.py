"""`hosts/lib/homelab-reconcile`'s udev arm.

Each test is a reconcile case of ADR-0022's H4 amendment, run against the stub `udevadm` of
`_reconcile_host.py`.

Run: uv run pytest hosts/lib/tests/reconcile/test_homelab_reconcile_udev.py
"""

import pytest
from _reconcile_arms import settled
from _reconcile_host import Node

RULE = "99-homelab-nut-apc.rules"
RELOAD = ["control", "--reload-rules"]
TRIGGER = ["trigger", "--subsystem-match=usb"]


@pytest.fixture
def node(tmp_path) -> Node:
    return Node(tmp_path)


def test_a_new_rule_reloads_then_triggers_once_and_an_unchanged_rule_does_not(node):
    node.rule(RULE)
    settled(node)
    assert node.udevadm() == [RELOAD, TRIGGER]
    assert list(node.applied()["udev"]) == [f"/usr/lib/udev/rules.d/{RULE}"]
    settled(node)
    assert node.udevadm() == []

    node.rule(RULE, 'ACTION=="add", MODE="0660"\n')
    settled(node)
    assert node.udevadm() == [RELOAD, TRIGGER], "a changed hash is a new rule"


def test_a_dropped_rule_makes_no_udevadm_call_and_leaves_the_record(node):
    node.rule(RULE)
    settled(node)
    node.drop_rule(RULE)
    settled(node)
    assert node.udevadm() == []
    assert "udev" not in node.applied()
    # Shipped again, the rule is new again.
    node.rule(RULE)
    settled(node)
    assert node.udevadm() == [RELOAD, TRIGGER]


def test_a_failed_trigger_fails_the_run_and_the_next_run_retries_it(node):
    node.rule(RULE)
    node.state["fail"] = ["udevadm trigger"]
    result = node.run()
    assert result.returncode == 1
    assert node.udevadm() == [RELOAD, TRIGGER]
    assert "udev" not in node.applied()
    node.state["fail"] = []
    settled(node)
    assert node.udevadm() == [RELOAD, TRIGGER]

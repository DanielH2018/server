"""Reconcile's ufw arm, against a stub `ufw` that replays what ufw 0.36.2-6 does.

The stub is `_reconcile_stub.py:ufw`. homelab-updater holds the host on a failed run, so these
tests read `applied()["result"]`.

Run: uv run pytest hosts/lib/tests/reconcile/test_reconcile_ufw_arm.py
"""

import pytest
from _reconcile_arms import base, metrics
from _reconcile_host import V1, Node

LAN = "allow from 192.0.2.0/24 to any port 22 proto tcp"
LAN_SSH = {
    "id": "lan-ssh",
    "spec": LAN,
    "keep": True,
    "position": "first",
    "before": "ssh-limit",
}
SSH_LIMIT = {
    "id": "ssh-limit",
    "spec": "limit 22/tcp",
    "keep": True,
    "position": "last",
    "before": None,
}
WEB = {
    "id": "web",
    "spec": "allow 80/tcp",
    "keep": False,
    "position": "last",
    "before": None,
}
RULES = (LAN_SSH, SSH_LIMIT, WEB)
LABELS = {
    LAN: "homelab:keep:lan-ssh",
    "limit 22/tcp": "homelab:keep:ssh-limit",
    "allow 80/tcp": "homelab:web",
}

DRIFT = 'homelab_host_reconcile_drift{host="daniel-pi0",arm="ufw"}'


@pytest.fixture
def node(tmp_path) -> Node:
    return base(Node(tmp_path))


def declare(node: Node, *rules: dict, legacy: tuple = ()) -> None:
    node.manifest["reconcilers"] = ["ufw"]
    node.manifest["ufw"] = {"rules": list(rules), "legacy": list(legacy)}


def have(node: Node, *rules: tuple[str, str], active: bool = True) -> None:
    node.state["ufw"] = {
        "active": active,
        "rules": [list(r) for r in rules],
        "fail": [],
    }


def added(node: Node) -> list[tuple[str, str]]:
    return [tuple(rule) for rule in node.state["ufw"]["rules"]]


def ufw_calls(node: Node) -> list[list[str]]:
    return [call["argv"][1:] for call in node.calls("ufw")]


def writes(node: Node) -> list[list[str]]:
    reads = (
        ["show", "added"],
        ["status"],
        ["status", "numbered"],
        ["status", "verbose"],
    )
    return [argv for argv in ufw_calls(node) if argv not in reads]


# Steps 1 and 2: the policies, the adds, the adoption of rules that predate the arm.


def test_declared_rules_are_added_with_their_labels_and_the_defaults_are_set(node):
    have(node)
    declare(node, *RULES)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert added(node) == [(spec, label) for spec, label in LABELS.items()]
    assert node.state["ufw"]["defaults"] == ["deny incoming", "allow outgoing"]
    assert not [argv for argv in ufw_calls(node) if "routed" in argv]
    # ufw refuses `insert 1` on an empty list, so the first-position rule is appended.
    assert not [argv for argv in ufw_calls(node) if argv[:1] == ["insert"]]
    assert node.applied()["ufw"] == {"ids": ["lan-ssh", "ssh-limit", "web"]}


def test_a_first_position_rule_is_inserted_at_the_top_of_a_non_empty_list(node):
    have(node, ("allow 9/tcp", ""))
    declare(node, LAN_SSH, SSH_LIMIT)

    node.run()

    assert added(node)[0] == (LAN, LABELS[LAN])
    assert ["insert", "1", *LAN.split(), "comment", LABELS[LAN]] in ufw_calls(node)


def test_a_rule_that_predates_the_arm_is_adopted_in_place_by_appending_it_again(node):
    # ufw prints "Skipping inserting existing rule" for `insert` and keeps the old comment, so a
    # first-position rule that exists is relabelled with the append form.
    have(node, (LAN, ""), ("limit 22/tcp", ""))
    declare(node, LAN_SSH, SSH_LIMIT)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert added(node) == [(LAN, LABELS[LAN]), ("limit 22/tcp", LABELS["limit 22/tcp"])]
    assert not [argv for argv in ufw_calls(node) if argv[:1] == ["insert"]]


def test_a_second_run_changes_nothing(node):
    # `ufw default` on an active firewall stops and starts every chain even when unchanged, the
    # window where kube-router wipes the before chains.
    have(node)
    declare(node, *RULES)
    node.run()

    node.run()

    assert writes(node) == []


# Step 3: the order check.


def test_an_allow_rule_below_its_before_rule_fails_the_run_on_an_inactive_host(node):
    have(
        node, ("limit 22/tcp", LABELS["limit 22/tcp"]), (LAN, LABELS[LAN]), active=False
    )
    declare(node, LAN_SSH, SSH_LIMIT)

    result = node.run()

    assert result.returncode == 1
    assert "ufw order: lan-ssh must sort above ssh-limit" in result.stderr
    assert "not present with its label" not in result.stderr
    assert node.applied()["result"]["ok"] is False
    assert not [argv for argv in ufw_calls(node) if argv[:1] == ["delete"]], (
        "never repaired by deleting"
    )
    assert ["--force", "enable"] not in ufw_calls(node)


# Step 4: legacy rules.


LEGACY_WEB = {"spec": "allow 8080/tcp", "comment": "deploy_ui", "replaced_by": "web"}


def test_a_legacy_rule_is_deleted_only_after_its_replacement_is_present(node):
    have(node, ("allow 8080/tcp", "deploy_ui"))
    declare(node, WEB, legacy=(LEGACY_WEB,))

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert added(node) == [("allow 80/tcp", "homelab:web")]


def test_a_legacy_rule_stays_when_its_replacement_could_not_be_added(node):
    have(node, ("allow 8080/tcp", "deploy_ui"))
    node.state["ufw"]["fail"] = ["allow 80/tcp comment homelab:web"]
    declare(node, WEB, legacy=(LEGACY_WEB,))

    result = node.run()

    assert result.returncode == 1
    assert ("allow 8080/tcp", "deploy_ui") in added(node)


def test_a_legacy_entry_naming_an_adopted_spec_never_deletes_the_keep_rule(node):
    # Each legacy entry names the spec of the relabelled `limit 22/tcp`, so deleting it would
    # delete the keep rule. The second names its label too, so only the declared spec saves it.
    have(node, (LAN, ""), ("limit 22/tcp", ""))
    legacy = tuple(
        {"spec": "limit 22/tcp", "comment": comment, "replaced_by": "ssh-limit"}
        for comment in ("", LABELS["limit 22/tcp"])
    )
    declare(node, LAN_SSH, SSH_LIMIT, legacy=legacy)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert ("limit 22/tcp", "homelab:keep:ssh-limit") in added(node)


def test_an_uncommented_rule_no_legacy_entry_names_is_left_alone(node):
    have(node, ("allow 9/tcp", ""), ("allow 8080/tcp", "deploy_ui"))
    declare(node, WEB, legacy=(LEGACY_WEB,))

    node.run()

    assert ("allow 9/tcp", "") in added(node)


# Step 5: the floor.


def stale(count: int, keep: bool = False) -> list[tuple[str, str]]:
    prefix = "homelab:keep:" if keep else "homelab:"
    return [(f"allow {7000 + i}/tcp", f"{prefix}old{i}") for i in range(count)]


def three_stale(node: Node) -> None:
    have(node, *stale(3))
    declare(node, WEB, LAN_SSH, SSH_LIMIT)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert stale(3)[2] in added(node), "the third deletion waits for the next run"
    assert [rule for rule in added(node) if rule[1].startswith("homelab:old")] == [
        stale(3)[2]
    ]
    assert f"{DRIFT} 1" in metrics(node)


def test_the_next_run_deletes_the_rule_the_floor_kept(node):
    three_stale(node)

    node.run()

    assert not [rule for rule in added(node) if rule[1].startswith("homelab:old")]
    assert f"{DRIFT} 0" in metrics(node)


def test_a_keep_rule_that_is_no_longer_declared_is_drift_and_is_never_deleted(node):
    have(node, *stale(1, keep=True))
    declare(node, WEB, LAN_SSH, SSH_LIMIT)

    node.run()

    assert stale(1, keep=True)[0] in added(node)
    assert f"{DRIFT} 1" in metrics(node)


WIDE_WEB = ("allow from 198.51.100.0/24 to any port 80 proto tcp", "homelab:web")
NARROW_WEB = {**WEB, "spec": "allow from 198.51.100.5 to any port 80 proto tcp"}


def test_a_new_spec_under_an_id_replaces_the_old_rule(node):
    have(node, *((spec, LABELS[spec]) for spec in (LAN, "limit 22/tcp")), WIDE_WEB)
    declare(node, LAN_SSH, SSH_LIMIT, NARROW_WEB)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert [rule for rule in added(node) if rule[1] == "homelab:web"] == [
        (NARROW_WEB["spec"], "homelab:web")
    ]
    assert f"{DRIFT} 0" in metrics(node)


def test_the_old_rule_stays_when_its_replacement_could_not_be_added(node):
    have(node, WIDE_WEB)
    node.state["ufw"]["fail"] = [f"{NARROW_WEB['spec']} comment homelab:web"]
    declare(node, NARROW_WEB)

    result = node.run()

    assert result.returncode == 1
    assert added(node) == [WIDE_WEB]


def test_the_order_check_reads_the_declared_rule_not_an_old_one_with_its_label(node):
    deny = {**WEB, "id": "deny-web", "spec": "deny 80/tcp"}
    have(node, WIDE_WEB, ("deny 80/tcp", "homelab:deny-web"))
    declare(node, {**NARROW_WEB, "before": "deny-web"}, deny)

    result = node.run()

    assert result.returncode == 1
    assert "ufw order: web must sort above deny-web" in result.stderr
    assert WIDE_WEB in added(node)


def test_a_revert_that_drops_every_declaration_deletes_nothing_and_the_run_succeeds(
    node,
):
    have(node)
    declare(node, *RULES)
    assert node.run().returncode == 0
    node.manifest.pop("ufw")
    node.manifest["reconcilers"] = []
    before = added(node)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert added(node) == before, (
        "an empty declared set deletes nothing, keep rules included"
    )
    assert node.applied()["result"]["ok"] is True
    assert node.applied()["result"]["versions"] == {
        "homelab-updater": V1,
        "homelab-daniel-pi0": V1,
    }
    assert f"{DRIFT} 3" in metrics(node)


# Step 6: enabling.


def fresh_host(node: Node) -> None:
    have(node, active=False)
    declare(node, *RULES)


def test_an_inactive_host_is_enabled_only_after_every_keep_rule_was_added(node):
    fresh_host(node)
    node.state["ufw"]["policy"] = {"incoming": "deny", "outgoing": "allow"}

    result = node.run()

    assert result.returncode == 0, result.stderr
    # An inactive ufw prints no policy, so the arm sets both although both are right.
    assert node.state["ufw"]["defaults"] == ["deny incoming", "allow outgoing"]
    assert node.state["ufw"]["active"] is True
    calls = writes(node)
    enable = calls.index(["--force", "enable"])
    adds = [i for i, argv in enumerate(calls) if "comment" in argv]
    assert len(adds) == 3 and max(adds) < enable, (
        "ssh must be allowed before ufw is enabled"
    )


def test_ufw_is_not_enabled_unless_the_ssh_keep_rules_are_declared(node):
    # Over this set "every keep rule is present" is vacuously true.
    have(node, active=False)
    declare(node, WEB)

    result = node.run()

    assert result.returncode == 1
    assert node.state["ufw"]["active"] is False
    assert "keep rules" in result.stderr


def test_a_failed_enable_fails_the_run_and_the_host_holds(node):
    fresh_host(node)
    node.state["ufw"]["fail"] = ["--force enable"]

    result = node.run()

    assert result.returncode == 1
    assert node.applied()["result"]["ok"] is False


def test_a_relation_violated_after_the_enable_is_a_fault(node):
    # The enable succeeds, and the active ruleset then lists the allow rule below the limit.
    fresh_host(node)
    node.state["ufw"]["reorder_on_enable"] = True

    result = node.run()

    assert result.returncode == 1
    assert "ufw order after enable" in result.stderr
    assert node.applied()["result"]["ok"] is False


# Step 7: the loaded before chain still holds what before.rules loads.


def test_a_before_chain_without_the_loopback_accept_holds_the_host(node):
    # A restore of a snapshot taken mid-reload leaves only the user jump.
    have(node, *LABELS.items())
    declare(node, *RULES)
    node.state["ufw"]["before_input"] = [
        "-N ufw-before-input",
        "-A ufw-before-input -j ufw-user-input",
    ]

    result = node.run()

    assert result.returncode == 1
    assert "ufw-before-input lacks the loopback accept" in result.stderr
    assert node.applied()["result"]["ok"] is False
    assert writes(node) == [
        ["default", "deny", "incoming"],
        ["default", "allow", "outgoing"],
    ]

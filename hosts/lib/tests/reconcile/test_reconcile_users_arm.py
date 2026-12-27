"""Reconcile's users arm, against stub `getent`, `usermod` and `systemd-sysusers`.

homelab-updater holds the host on a failed run, so these tests read `applied()["result"]`.

Run: uv run pytest hosts/lib/tests/reconcile/test_reconcile_users_arm.py
"""

import pytest
from _reconcile_arms import base, metrics
from _reconcile_host import Node

CLAUDE = {
    "name": "claude",
    "uid": 1001,
    "gid": 1001,
    "home": "/home/claude",
    "shell": "/bin/bash",
    "comment": "Claude agent",
}
BOT = {**CLAUDE, "name": "bot", "uid": 1002, "gid": 1002, "home": "/home/bot"}
DRIFT = 'homelab_host_reconcile_drift{host="daniel-pi0",arm="users"}'


@pytest.fixture
def node(tmp_path) -> Node:
    return base(Node(tmp_path))


def declare(node: Node, *users: dict) -> None:
    node.manifest["reconcilers"] = ["users"]
    node.manifest["users"] = {"users": list(users)}


def commands(node: Node) -> list[str]:
    """The arm's changing commands, as `<command> <first argument>`."""
    return [
        f"{call['argv'][0]} {call['argv'][1]}"
        for call in node.calls()
        if call["argv"][0] in ("usermod", "systemd-sysusers")
    ]


def test_a_missing_user_is_created_by_sysusers_and_a_second_run_changes_nothing(node):
    declare(node, CLAUDE)
    node.state["sysusers"] = {"creates": {"claude": 1001}}

    first = node.run()
    second = node.run()

    assert first.returncode == 0, first.stderr
    assert node.state["users"] == {"claude": 1001}
    assert node.applied()["users"] == {"names": ["claude"], "expired": []}
    assert commands(node) == [], "the second run found the user and ran no change"
    assert second.returncode == 0, second.stderr
    assert f"{DRIFT} 0" in metrics(node)


# A uid or gid mismatch is a fault.


def test_a_declared_uid_that_differs_from_the_live_uid_fails_the_run(node):
    declare(node, CLAUDE, BOT)
    node.state["users"] = {"claude": 1000}
    node.state["sysusers"] = {"creates": {"bot": 1002}}

    result = node.run()

    assert result.returncode == 1
    assert "claude has uid 1000; the package declares 1001" in result.stderr
    assert node.applied()["result"]["ok"] is False
    assert commands(node) == [], "a faulted run creates nothing"


def test_a_declared_gid_that_differs_from_the_live_gid_fails_the_run(node):
    declare(node, CLAUDE)
    node.state["users"] = {"claude": 1001}
    node.state["gids"] = {"claude": 985}

    result = node.run()

    assert result.returncode == 1
    assert (
        "claude has gid 985 and group claude has gid 985; the package declares 1001 for both"
        in result.stderr
    )
    assert node.applied()["result"]["ok"] is False


def test_a_users_own_group_at_another_gid_fails_the_run(node):
    declare(node, CLAUDE)
    node.state["users"] = {"claude": 1001}
    node.state["group_gids"] = {"claude": 985}

    result = node.run()

    assert result.returncode == 1
    assert "claude has gid 1001 and group claude has gid 985" in result.stderr
    assert node.applied()["result"]["ok"] is False


def test_a_user_still_missing_after_sysusers_is_a_fault(node):
    declare(node, CLAUDE)
    node.state["sysusers"] = {"creates": {}}  # exits 0 and creates nothing

    result = node.run()

    assert result.returncode == 1
    assert node.applied()["result"]["ok"] is False


# A user leaving the list is expired, never deleted.


def two_users_then_one(node: Node) -> None:
    declare(node, CLAUDE, BOT)
    node.state["sysusers"] = {"creates": {"claude": 1001, "bot": 1002}}
    assert node.run().returncode == 0
    declare(node, CLAUDE)


def test_a_user_that_leaves_the_list_is_expired_and_never_deleted(node):
    two_users_then_one(node)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.state["expired"] == ["bot"]
    assert [c["argv"] for c in node.calls("usermod")] == [
        ["usermod", "--expiredate", "1", "bot"]
    ]
    assert "bot" in node.state["users"], "the account stays"
    assert node.applied()["users"] == {"names": ["claude"], "expired": ["bot"]}
    assert node.run().returncode == 0
    assert node.calls("usermod") == [], "the next run expires nothing again"
    assert node.applied()["users"]["expired"] == ["bot"], (
        "the next run keeps the record"
    )


def declared_again_after_expiry(node: Node) -> None:
    two_users_then_one(node)
    assert node.run().returncode == 0
    declare(node, CLAUDE, BOT)


def test_a_user_declared_again_has_its_expiry_cleared_and_leaves_the_record(node):
    declared_again_after_expiry(node)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert [c["argv"] for c in node.calls("usermod")] == [
        ["usermod", "--expiredate", "", "bot"]
    ]
    assert node.state["expired"] == []
    assert node.applied()["users"] == {"names": ["bot", "claude"], "expired": []}


def test_a_failed_clear_fails_the_run_and_the_next_run_tries_again(node):
    declared_again_after_expiry(node)
    node.state["fail_usermod"] = True

    failed = node.run()

    assert failed.returncode == 1
    assert node.applied()["users"] == {"names": ["bot", "claude"], "expired": ["bot"]}
    node.state["fail_usermod"] = False
    assert node.run().returncode == 0
    assert node.state["expired"] == []
    assert node.applied()["users"]["expired"] == []


def test_a_faulted_user_declared_again_stays_expired_and_recorded(node):
    declared_again_after_expiry(node)
    node.state["users"]["bot"] = 999

    result = node.run()

    assert result.returncode == 1
    assert node.calls("usermod") == []
    assert node.applied()["users"]["expired"] == ["bot"]


def test_a_failed_expiry_fails_the_run_and_the_name_stays_recorded(node):
    two_users_then_one(node)
    node.state["fail_usermod"] = True

    result = node.run()

    assert result.returncode == 1
    assert node.applied()["users"] == {"names": ["bot", "claude"], "expired": []}


def test_a_revert_that_declares_no_users_expires_nobody_and_the_run_succeeds(node):
    declare(node, CLAUDE, BOT)
    node.state["sysusers"] = {"creates": {"claude": 1001, "bot": 1002}}
    assert node.run().returncode == 0
    node.manifest.pop("users")
    node.manifest["reconcilers"] = []

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.calls("usermod") == [], "an empty declared set expires nothing"
    assert node.applied()["result"]["ok"] is True
    assert node.applied()["users"] == {"names": ["bot", "claude"], "expired": []}
    assert f"{DRIFT} 2" in metrics(node)

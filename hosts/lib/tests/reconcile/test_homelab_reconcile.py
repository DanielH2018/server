"""`hosts/lib/homelab-reconcile` against a stub `systemctl` and a stub dpkg lock.

A case that needs a previous state runs reconcile once to write it, changes the package, and
runs again. `_reconcile_host.py` is the fake host.

Run: uv run pytest hosts/lib/tests/reconcile/test_homelab_reconcile.py
"""

import fcntl

import pytest
from _reconcile_arms import base, settled
from _reconcile_host import UNIT_DIR, V1, Node

V2 = "0.101+gbbbbbbbbbbbb"


@pytest.fixture
def node(tmp_path) -> Node:
    return base(Node(tmp_path))


# Step 1: stopping what the package dropped.


def test_a_unit_dropped_from_the_manifest_is_stopped(node):
    node.unit("homelab-pi-gz.service", active="active")
    node.unit("homelab-pi-sd.service", active="active")
    settled(node)
    node.drop("homelab-pi-gz.service")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == [["stop", "homelab-pi-gz.service"]]
    assert "homelab-pi-gz.service" not in node.applied()["units"]


def test_a_loaded_homelab_unit_whose_file_has_gone_is_stopped(node):
    # No manifest ever named it, so only its LoadState marks it.
    node.state["units"]["homelab-stray.service"] = {
        "load": "not-found",
        "active": "active",
        "enabled": "disabled",
    }

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == [["stop", "homelab-stray.service"]]


def test_a_dropped_template_is_not_stopped_and_later_runs_succeed(node):
    node.unit("homelab-claude-land@.service")
    settled(node)
    node.drop("homelab-claude-land@.service")

    for _ in range(2):
        result = node.run()

        assert result.returncode == 0, result.stderr
        assert node.actions() == []
        assert "homelab-claude-land@.service" not in node.applied()["units"]


def test_a_dropped_foreign_unit_whose_file_has_gone_is_stopped_and_not_restarted(node):
    node.unit("deploy-ui.service", active="active")
    settled(node)
    node.drop("deploy-ui.service")
    node.state["units"]["deploy-ui.service"]["load"] = "not-found"
    # A host this fault already holds has the unit in its restart queue.
    node.queue("deploy-ui.service")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == [["stop", "deploy-ui.service"]]
    assert "deploy-ui.service" not in node.applied()["units"]
    assert node.pending() == []


def test_a_foreign_unit_whose_stop_fails_is_stopped_again_by_the_next_run(node):
    node.unit("deploy-ui.service", active="active")
    settled(node)
    node.drop("deploy-ui.service")
    node.state["units"]["deploy-ui.service"]["load"] = "not-found"
    node.state["fail"].append("stop deploy-ui.service")
    node.queue("deploy-ui.service")

    for _ in range(2):
        result = node.run()

        assert result.returncode == 1
        assert node.actions() == [["stop", "deploy-ui.service"]]


def test_a_foreign_unit_that_lost_only_its_dropin_is_restarted_and_not_stopped(node):
    node.unit("rsyslog.service", active="active")
    node.write_dropin("rsyslog.service", "[Service]\nEnvironment=A=1\n")
    settled(node)
    del node.manifest["units"]["rsyslog.service"]
    (node.root / UNIT_DIR / "rsyslog.service.d/50-homelab.conf").unlink()

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == [["restart", "rsyslog.service"]]


def test_a_timer_whose_link_was_dropped_is_stopped_and_its_service_is_not(node):
    node.unit("homelab-pi-sd.timer", active="active", linked=True)
    node.unit("homelab-pi-sd.service", active="active")
    settled(node)
    node.unlink("homelab-pi-sd.timer")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == [["stop", "homelab-pi-sd.timer"]]
    assert node.state["units"]["homelab-pi-sd.service"]["active"] == "active"


def test_a_service_whose_link_was_dropped_is_stopped_whatever_its_policy(node):
    node.unit("homelab-rc.service", active="active", linked=True, policy="manual")
    settled(node)
    node.unlink("homelab-rc.service")

    settled(node)

    assert node.actions() == [["stop", "homelab-rc.service"]]


# Step 3: the restart policy for a changed unit.


def test_a_changed_active_service_and_an_enabled_timer_are_each_restarted_once(node):
    node.unit("homelab-pi-sd.service", active="active")
    node.unit("homelab-pi-sd.timer", active="active", linked=True)
    node.unit("homelab-pi-gz.service")
    settled(node)
    for name in (
        "homelab-pi-sd.service",
        "homelab-pi-sd.timer",
        "homelab-pi-gz.service",
    ):
        node.write_unit(name, "[Unit]\nDescription=changed\n")

    result = node.run()

    assert result.returncode == 0, result.stderr
    # The inactive service with no enable link is left for its next start.
    assert node.actions() == [
        ["restart", "homelab-pi-sd.service"],
        ["restart", "homelab-pi-sd.timer"],
    ]


def test_a_masked_timer_whose_hash_changed_is_never_touched_and_the_run_succeeds(node):
    node.unit("homelab-pi-sd.timer", active="active", linked=True)
    settled(node)
    node.state["units"]["homelab-pi-sd.timer"].update(load="masked", active="inactive")
    node.write_unit("homelab-pi-sd.timer", "[Timer]\nOnCalendar=hourly\n")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == []
    assert node.applied()["result"]["ok"] is True


def test_a_manual_service_is_never_restarted(node):
    node.state["units"]["homelab-updater.service"]["active"] = "active"
    settled(node)
    node.write_unit("homelab-updater.service", "[Service]\nExecStart=/bin/true\n")
    # The manifest's flag is not what keeps it: reconcile names both services itself.
    node.manifest["units"]["homelab-updater.service"] = {}

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == []


def test_a_unit_systemctl_refuses_leaves_the_others_read_one_at_a_time(node):
    # One `systemctl show` reads every unit, and one bad name makes it answer for none.
    node.unit("homelab-a.timer", linked=True)
    node.unit("homelab-pi-sd.timer", linked=True, load="masked")
    node.state["fail"].append("show homelab-a.timer")

    settled(node)

    assert ["restart", "homelab-pi-sd.timer"] not in node.actions()
    shows = [c["argv"][4:] for c in node.calls("systemctl") if c["argv"][1] == "show"]
    assert ["homelab-pi-sd.timer"] in shows


# Step 4: leftover files.


def test_a_listed_file_and_empty_directory_are_removed_and_a_missing_one_is_ignored(
    node,
):
    stray = node.root / "etc/homelab/interim/stray"
    stray.parent.mkdir(parents=True)
    stray.write_text("")
    node.manifest["legacy"] = [
        "/etc/homelab/interim/stray",
        "/etc/homelab/interim",
        "/usr/local/bin/gone",
    ]

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert not stray.parent.exists()


def test_a_listed_directory_that_still_holds_a_file_is_kept_with_a_warning(node):
    interim = node.root / "etc/homelab/interim"
    interim.mkdir(parents=True)
    (interim / "unnamed").write_text("")
    node.manifest["legacy"] = ["/etc/homelab/interim"]

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert (interim / "unnamed").exists()
    assert "cannot remove /etc/homelab/interim" in result.stderr


# The dpkg lock and the record.


def test_started_while_the_lock_is_held_reconcile_waits_and_reads_the_later_manifest(
    node,
):
    node.unit("homelab-pi-sd.timer", linked=False)
    with node.lock.open("r+") as held:
        fcntl.lockf(held, fcntl.LOCK_EX)
        process = node.start()
        node.wait_until_blocked(process)
        assert node.calls("systemctl") == []
        # The transaction holding the lock ships a link before it ends.
        node.manifest["enable_links"].append("homelab-pi-sd.timer")
        node.write_manifest()

    assert node.finish(process) == 0
    assert ["restart", "homelab-pi-sd.timer"] in node.actions()
    assert all(call["lock_free"] for call in node.calls("systemctl"))


def test_a_package_not_ii_records_a_failed_result_and_acts_on_nothing(node):
    node.unit("homelab-pi-sd.timer", linked=True)
    node.state["installed"]["homelab-daniel-pi0"] = ["iU ", V2]

    result = node.run()

    assert result.returncode == 1
    assert node.actions() == []
    record = node.applied()["result"]
    assert record["ok"] is False
    assert record["versions"] == {"homelab-updater": V1, "homelab-daniel-pi0": V2}
    assert "last_ok" not in node.applied()


def test_a_failed_restart_keeps_its_old_hash_and_the_next_run_retries_only_it(node):
    node.unit("homelab-pi-sd.service", active="active")
    node.unit("homelab-pi-gz.service", active="active")
    settled(node)
    before = node.applied()
    for name in ("homelab-pi-sd.service", "homelab-pi-gz.service"):
        node.write_unit(name, "[Service]\nExecStart=/bin/false\n")
    node.state["fail"] = ["restart homelab-pi-sd.service"]

    failed = node.run()

    assert failed.returncode == 1
    applied = node.applied()
    assert applied["result"]["ok"] is False
    assert applied["last_ok"] == before["result"]
    assert (
        applied["units"]["homelab-pi-sd.service"]
        == before["units"]["homelab-pi-sd.service"]
    )
    assert (
        applied["units"]["homelab-pi-gz.service"]
        != before["units"]["homelab-pi-gz.service"]
    )

    node.state["fail"] = []
    retried = node.run()

    assert retried.returncode == 0, retried.stderr
    assert node.actions() == [["restart", "homelab-pi-sd.service"]]
    assert node.applied()["result"]["ok"] is True

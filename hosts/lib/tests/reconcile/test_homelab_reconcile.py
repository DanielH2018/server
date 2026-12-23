"""`hosts/lib/homelab-reconcile` against a stub `systemctl` and a stub dpkg lock.

A case that needs a previous state
runs reconcile once to write it, changes the package, and runs again. `_reconcile_host.py` is
the fake host.

Run: uv run pytest hosts/lib/tests/reconcile/test_homelab_reconcile.py
"""

import fcntl
import json
import os
import time
from pathlib import Path

import pytest
from _reconcile_host import UNIT_DIR, V1, Node

V2 = "0.101+gbbbbbbbbbbbb"


@pytest.fixture
def node(tmp_path) -> Node:
    node = Node(tmp_path)
    node.unit("homelab-updater.service", policy="manual")
    node.unit("homelab-updater.timer")
    node.unit("homelab-reconcile.service", policy="manual")
    return node


def settled(node: Node) -> None:
    """Run reconcile once, so the next run has a previous state to compare with."""
    result = node.run()
    assert result.returncode == 0, result.stderr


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
    node.unit("homelab-rootq@.service")
    settled(node)
    node.drop("homelab-rootq@.service")

    for _ in range(2):
        result = node.run()

        assert result.returncode == 0, result.stderr
        assert node.actions() == []
        assert "homelab-rootq@.service" not in node.applied()["units"]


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
    node.unit("fail2ban.service", active="active")
    node.write_dropin("fail2ban.service", "[Service]\nEnvironment=A=1\n")
    settled(node)
    del node.manifest["units"]["fail2ban.service"]
    (node.root / UNIT_DIR / "fail2ban.service.d/50-homelab.conf").unlink()

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == [["restart", "fail2ban.service"]]


def test_a_timer_whose_link_was_dropped_is_stopped_and_its_service_is_not(node):
    node.unit("homelab-pi-sd.timer", active="active", linked=True)
    node.unit("homelab-pi-sd.service", active="active")
    settled(node)
    node.unlink("homelab-pi-sd.timer")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == [["stop", "homelab-pi-sd.timer"]]
    assert node.state["units"]["homelab-pi-sd.service"]["active"] == "active"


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


def test_an_inactive_timer_with_no_link_stays_inactive_when_its_dropin_changes(node):
    # A timer with a drop-in and no enable link.
    node.write_dropin("homelab-updater.timer", "[Timer]\nOnCalendar=\n")
    first = node.run()
    node.write_dropin(
        "homelab-updater.timer", "[Timer]\nOnCalendar=\nOnCalendar=*:05\n"
    )

    second = node.run()

    assert first.returncode == second.returncode == 0, second.stderr
    assert node.actions() == []
    assert node.state["units"]["homelab-updater.timer"]["active"] == "inactive"


def test_a_first_run_with_no_state_leaves_an_unlinked_timer_inactive(node):
    node.write_dropin("homelab-updater.timer", "[Timer]\nOnCalendar=\n")
    assert not node.applied_path.exists()

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == []
    assert node.state["units"]["homelab-updater.timer"]["active"] == "inactive"


def test_a_disarmed_recovery_timer_stays_stopped_when_its_file_changes_later(node):
    node.unit("homelab-pi-recovery.timer", active="active", linked=True)
    settled(node)
    node.unlink("homelab-pi-recovery.timer")
    settled(node)
    node.write_unit("homelab-pi-recovery.timer", "[Timer]\nOnBootSec=10min\n")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.actions() == []
    assert node.state["units"]["homelab-pi-recovery.timer"]["active"] == "inactive"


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


def test_a_masked_unit_is_never_started_and_an_unmasked_one_is(node):
    node.unit("homelab-pi-sd.timer", linked=True, load="masked")
    node.unit("homelab-pi-gz.timer", linked=True)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert ["restart", "homelab-pi-gz.timer"] in node.actions()
    assert ["restart", "homelab-pi-sd.timer"] not in node.actions()


# Step 4: legacy entries.


TIMER = "homelab-gc.timer"
CRON_ENTRY = {"path": "/etc/cron.d/gc"}


def replaced_cron(node: Node) -> Path:
    """Ship a linked timer and the legacy cron file its component retires."""
    node.unit(TIMER, linked=True)
    cron = node.root / "etc/cron.d/gc"
    cron.parent.mkdir(parents=True, exist_ok=True)
    cron.write_text("0 4 * * 0 root /usr/local/bin/gc.sh\n")
    node.manifest["legacy"].append(CRON_ENTRY)
    node.manifest["handoffs"] = [{"units": [TIMER], "legacy": [CRON_ENTRY]}]
    return cron


def test_a_failed_restart_keeps_the_legacy_entry_until_the_unit_starts(node):
    cron = replaced_cron(node)
    node.state["fail"].append(f"restart {TIMER}")

    result = node.run()

    assert result.returncode == 1
    assert cron.exists()
    assert node.applied()["retired"] == []
    assert f"{TIMER} failed to start" in result.stdout + result.stderr

    node.state["fail"].clear()

    assert node.run().returncode == 0
    assert not cron.exists()
    assert len(node.applied()["retired"]) == 1


def test_a_failed_start_keeps_the_legacy_entry(node):
    cron = replaced_cron(node)
    node.manifest["legacy"].clear()
    settled(node)
    node.manifest["legacy"].append(CRON_ENTRY)
    node.state["units"][TIMER]["active"] = "inactive"
    node.state["fail"].append(f"start {TIMER}")

    assert node.run().returncode == 1
    assert ["start", TIMER] in node.actions()
    assert cron.exists()
    assert node.applied()["retired"] == []


def test_a_failed_activation_restart_keeps_the_legacy_entry(node):
    cron = replaced_cron(node)
    node.manifest["legacy"].clear()
    settled(node)
    node.manifest["legacy"].append(CRON_ENTRY)
    setup = node.root / "usr/lib/homelab/gc-setup"
    setup.parent.mkdir(parents=True, exist_ok=True)
    setup.write_text("#!/bin/sh\n")
    node.manifest["activations"] = {"/usr/lib/homelab/gc-setup": f"try-restart:{TIMER}"}
    node.state["fail"].append(f"try-restart {TIMER}")

    result = node.run()

    assert result.returncode == 1
    assert ["try-restart", TIMER] in node.actions()
    assert cron.exists()
    assert node.applied()["retired"] == []
    assert f"{TIMER} failed to start" in result.stdout + result.stderr


def test_a_failed_unit_of_another_spec_keeps_no_legacy_entry(node):
    cron = replaced_cron(node)
    node.unit("homelab-other.timer", linked=True)
    node.state["fail"].append("restart homelab-other.timer")

    assert node.run().returncode == 1
    assert not cron.exists()
    assert len(node.applied()["retired"]) == 1


def test_a_legacy_cron_line_is_removed_and_the_rest_of_the_crontab_kept(node):
    node.state["crontabs"]["ubuntu"] = (
        "#Ansible: pi-sd-health\n*/5 * * * * /usr/local/bin/pi-sd-health.sh\n"
        "#Ansible: other\n0 1 * * * /bin/true\n"
    )
    node.manifest["legacy"].append({"cron": "pi-sd-health", "user": "ubuntu"})

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.state["crontabs"]["ubuntu"] == "#Ansible: other\n0 1 * * * /bin/true\n"
    assert len(node.applied()["retired"]) == 1


def test_a_legacy_cron_on_a_host_without_crontab_counts_as_retired(node):
    # PATH holds only the stubs, so this box's own /usr/bin/crontab cannot stand in for the missing
    # one.
    (node.bin / "crontab").unlink()
    node.path = str(node.bin)
    node.manifest["legacy"].append({"cron": "pi-sd-health", "user": "ubuntu"})

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert len(node.applied()["retired"]) == 1


def test_a_crontab_that_will_not_run_leaves_the_cron_unretired(node):
    # Present but failing with the shell's command-not-found code: not an absent binary.
    (node.bin / "crontab").write_text("#!/bin/sh\nexit 127\n")
    node.manifest["legacy"].append({"cron": "pi-sd-health", "user": "ubuntu"})

    result = node.run()

    assert result.returncode != 0
    assert node.applied()["retired"] == []


def test_a_crontab_that_fails_otherwise_leaves_the_cron_unretired(node):
    (node.bin / "crontab").write_text(
        "#!/bin/sh\necho 'permission denied' >&2\nexit 1\n"
    )
    node.manifest["legacy"].append({"cron": "pi-sd-health", "user": "ubuntu"})

    result = node.run()

    assert result.returncode != 0
    assert node.applied()["retired"] == []


def test_a_path_dpkg_reports_as_owned_is_never_removed_and_an_unowned_one_is(node):
    for name in ("owned", "stray"):
        path = node.root / "usr/local/bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        node.manifest["legacy"].append({"path": f"/usr/local/bin/{name}"})
    node.state["owned"] = ["/usr/local/bin/owned"]

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert (node.root / "usr/local/bin/owned").exists()
    assert not (node.root / "usr/local/bin/stray").exists()


CONFFILE = "/etc/logrotate.d/cloud-init"


def legacy_conffile(node, *, obsolete: bool):
    path = node.root / CONFFILE.lstrip("/")
    path.parent.mkdir(parents=True)
    path.write_text("")
    node.manifest["legacy"].append({"path": CONFFILE})
    node.state["owned"] = [CONFFILE]
    node.state["conffiles"] = {"some-package": [CONFFILE]}
    node.state["obsolete"] = [CONFFILE] if obsolete else []
    return path


def test_a_legacy_path_its_owner_lists_as_an_obsolete_conffile_is_removed(node):
    path = legacy_conffile(node, obsolete=True)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert not path.exists()


def test_a_live_conffile_waits_unretired_and_goes_once_an_upgrade_makes_it_obsolete(
    node,
):
    path = legacy_conffile(node, obsolete=False)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert path.exists()
    assert node.applied()["retired"] == []
    node.state["obsolete"] = [
        CONFFILE
    ]  # the release upgrade moved it to another package

    assert node.run().returncode == 0
    assert not path.exists()


def test_a_dpkg_query_that_cannot_list_conffiles_keeps_the_entry_and_fails_the_run(
    node,
):
    path = legacy_conffile(node, obsolete=True)
    node.state["fail"].append("dpkg-query -W")

    result = node.run()

    assert result.returncode == 1
    assert path.exists()
    assert node.applied()["retired"] == []


def test_an_empty_legacy_directory_listed_after_its_files_is_removed(node):
    interim = node.root / "etc/homelab/interim"
    interim.mkdir(parents=True)
    (interim / "token").write_text("")
    node.manifest["legacy"].append({"path": "/etc/homelab/interim/token"})
    node.manifest["legacy"].append({"path": "/etc/homelab/interim"})

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert not interim.exists()
    assert len(node.applied()["retired"]) == 2


def test_a_legacy_directory_that_still_holds_a_file_is_kept_and_fails_the_run(node):
    interim = node.root / "etc/homelab/interim"
    interim.mkdir(parents=True)
    (interim / "unnamed").write_text("")
    node.manifest["legacy"].append({"path": "/etc/homelab/interim"})

    result = node.run()

    assert result.returncode == 1
    assert (interim / "unnamed").exists()
    assert node.applied()["retired"] == []


APT_TIMER = "apt-daily-upgrade.timer"
ETC_DROPIN = f"/etc/systemd/system/{APT_TIMER}.d/quiet-hour.conf"


def planted_dropin(node) -> Path:
    """An enabled timer, settled, then a drop-in under /etc that the package lists as legacy."""
    node.unit(APT_TIMER, active="active", enabled="enabled")
    settled(node)
    dropin = node.root / ETC_DROPIN.lstrip("/")
    dropin.parent.mkdir(parents=True)
    dropin.write_text("[Timer]\nOnCalendar=\nOnCalendar=*-*-* 05:20\n")
    node.manifest["legacy"].append({"path": ETC_DROPIN})
    node.manifest["legacy"].append({"path": str(Path(ETC_DROPIN).parent)})
    return dropin


def test_a_legacy_dropin_under_etc_is_removed_then_systemd_reloads_and_its_unit_restarts(
    node,
):
    dropin = planted_dropin(node)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert not dropin.parent.exists()
    verbs = [call["argv"][1] for call in node.calls("systemctl")]
    assert verbs.index("daemon-reload") < verbs.index("restart")
    assert node.actions() == [["restart", APT_TIMER]]
    assert len(node.applied()["retired"]) == 2


def test_a_failed_reload_keeps_the_dropin_entries_until_a_reload_succeeds(node):
    planted_dropin(node)
    node.state["fail"] = ["daemon-reload"]

    failed = node.run()

    assert failed.returncode == 1
    assert node.actions() == []
    assert node.applied()["retired"] == []

    node.state["fail"] = []
    retried = node.run()

    assert retried.returncode == 0, retried.stderr
    assert node.actions() == [["restart", APT_TIMER]]
    assert len(node.applied()["retired"]) == 2


def test_a_retired_path_with_a_trailing_slash_keeps_its_recorded_key(node):
    olddir = node.root / "usr/local/bin/olddir"
    olddir.mkdir(parents=True)
    key = '{"path": "/usr/local/bin/olddir/"}'
    node.manifest["legacy"].append({"path": "/usr/local/bin/olddir/"})
    node.applied_path.parent.mkdir(parents=True)
    node.applied_path.write_text(json.dumps({"retired": [key]}))

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.applied()["retired"] == [key]
    assert olddir.exists(), "an entry already retired is not retired again"


# The dpkg lock and the record.


def _waiting_on(lock: os.PathLike) -> bool:
    """True when some process is blocked in a lock request on `lock`'s inode."""
    inode = os.stat(lock).st_ino
    with open("/proc/locks") as locks:
        return any("->" in line and f":{inode} " in line for line in locks)


def test_started_while_the_lock_is_held_reconcile_waits_and_reads_the_later_manifest(
    node,
):
    node.unit("homelab-pi-sd.timer", linked=False)
    with node.lock.open("r+") as held:
        fcntl.lockf(held, fcntl.LOCK_EX)
        process = node.start()
        deadline = time.monotonic() + 30
        while not _waiting_on(node.lock):
            assert process.poll() is None, process.communicate()
            assert time.monotonic() < deadline, "reconcile never waited on the lock"
            time.sleep(0.01)
        assert node.calls("systemctl") == []
        # The transaction holding the lock ships a link before it ends.
        node.manifest["enable_links"].append("homelab-pi-sd.timer")
        node.write_manifest()

    assert node.finish(process) == 0
    assert ["restart", "homelab-pi-sd.timer"] in node.actions()
    assert all(call["lock_free"] for call in node.calls("systemctl"))


def test_a_package_not_ii_records_a_failed_result_and_acts_on_nothing(node):
    node.unit("homelab-pi-sd.timer", linked=True)
    node.state["installed"]["homelab-daniel-pi"] = ["iU ", V2]

    result = node.run()

    assert result.returncode == 1
    assert node.actions() == []
    record = node.applied()["result"]
    assert record["ok"] is False
    assert record["versions"] == {"homelab-updater": V1, "homelab-daniel-pi": V2}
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


def test_a_record_entry_of_the_wrong_type_reads_as_absent(node):
    node.manifest["legacy"].append({"path": "/usr/local/bin/old"})
    node.applied_path.parent.mkdir(parents=True)
    node.applied_path.write_text(json.dumps({"retired": [{"path": "/old"}]}))

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.applied()["retired"] == ['{"path": "/usr/local/bin/old"}']

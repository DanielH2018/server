"""`hosts/lib/homelab-reconcile`'s restart contract and secrets step.

Each test is a reconcile case of ADR-0022's H4 amendment, run against the stub `systemctl` of
`_reconcile_host.py`. The fixture is daniel-server's shape: a package that ships `secrets-unit`,
and `nut-monitor`, another package's unit, which a persisted output feeds.

Run: uv run pytest hosts/lib/tests/reconcile/test_homelab_reconcile_restart.py
"""

import json

import pytest
from _reconcile_arms import PROM, TEXTFILE, settled
from _reconcile_host import SECRETS_UNIT, Node


NUT = "nut-monitor.service"
UPSMON = "etc/nut/upsmon.conf"
SECRETS_RESTART = f"restart {SECRETS_UNIT}"
# What a successful `homelab-secrets` run leaves: the persisted output, and its dependent queued.
WRITES_UPSMON = {
    "write": {f"/var/lib/homelab-secrets/{UPSMON}": "rendered\n"},
    "queue": [NUT],
}


@pytest.fixture
def node(tmp_path) -> Node:
    node = Node(tmp_path)
    node.unit("homelab-updater.service", policy="manual")
    node.unit("homelab-reconcile.service", policy="manual")
    node.unit(NUT, active="active", enabled="enabled")
    node.write_dropin(
        NUT, "[Service]\nEnvironment=NUT_CONFPATH=/var/lib/homelab-secrets\n"
    )
    node.secrets(
        outputs=[{"destination": UPSMON, "persist": True, "dependents": [NUT]}]
    )
    node.state["effects"] = {SECRETS_RESTART: WRITES_UPSMON}
    return node


def names(node: Node, unit: str) -> list[list[str]]:
    return [call for call in node.writes() if call[-1] == unit]


# The secrets step and the restart set.


def test_the_secrets_step_runs_first_and_each_dependent_is_restarted_once_without_no_block(
    node,
):
    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.writes() == [
        ["restart", SECRETS_UNIT],
        ["reset-failed", NUT],
        ["restart", NUT],
    ]
    assert all("--no-block" not in call["argv"] for call in node.calls("systemctl"))
    assert node.applied()["secrets_inputs_sha256"] == "a" * 64
    assert node.pending() == []


def test_a_changed_digest_or_an_inactive_unit_reruns_the_secrets_step(node):
    settled(node)
    node.manifest["secrets_inputs_sha256"] = "b" * 64
    assert node.run().returncode == 0
    assert node.writes() == [
        ["restart", SECRETS_UNIT],
        ["reset-failed", NUT],
        ["restart", NUT],
    ]

    node.state["units"][SECRETS_UNIT]["active"] = "inactive"
    assert node.run().returncode == 0
    assert node.writes() == [
        ["restart", SECRETS_UNIT],
        ["reset-failed", NUT],
        ["restart", NUT],
    ]

    node.write_unit(SECRETS_UNIT, "[Service]\nType=oneshot\nTimeoutStartSec=90\n")
    settled(node)
    assert names(node, SECRETS_UNIT) == [["restart", SECRETS_UNIT]], "not in step 3 too"


def test_a_pending_unit_is_restarted_once_although_this_runs_secrets_step_added_nothing(
    node,
):
    # A run killed after the secrets step left it queued; the next run finds nothing to add.
    settled(node)
    node.queue(NUT)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.writes() == [["reset-failed", NUT], ["restart", NUT]]
    assert node.pending() == []


def test_a_pending_manual_unit_is_dropped_unrestarted(node):
    node.unit("homelab-thing.service", active="active", linked=True, policy="manual")
    settled(node)
    node.queue("homelab-thing.service")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert node.writes() == []
    assert node.pending() == []


# One call per unit, and the reset before it.


def test_a_failed_unit_at_its_start_limit_is_reset_before_the_start_and_starts(node):
    node.unit("homelab-wireguard.service", active="active", linked=True)
    settled(node)
    node.state["units"]["homelab-wireguard.service"].update(active="failed", limit=True)

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert names(node, "homelab-wireguard.service") == [
        ["reset-failed", "homelab-wireguard.service"],
        ["start", "homelab-wireguard.service"],
    ]
    assert node.state["units"]["homelab-wireguard.service"]["active"] == "active"


@pytest.mark.parametrize("running", [True, False])
def test_a_changed_socket_restarts_with_its_running_service_stopped(node, running):
    active = "active" if running else "inactive"
    enabled = "enabled" if running else "disabled"
    node.unit("libvirtd.service", active=active, enabled=enabled)
    node.unit("libvirtd.socket", active="active", enabled="enabled")
    settled(node)
    node.write_dropin("libvirtd.socket", "[Socket]\nSocketGroup=root\n")

    result = node.run()

    assert result.returncode == 0, result.stderr
    socket = [["reset-failed", "libvirtd.socket"], ["restart", "libvirtd.socket"]]
    if running:
        socket.insert(1, ["stop", "libvirtd.service"])
        socket.append(["start", "libvirtd.service"])
    assert node.writes() == socket
    assert node.state["units"]["libvirtd.service"]["active"] == active


def test_each_restart_is_timed_in_the_metrics_file_even_when_it_fails(node):
    """A rule compares this time with the unit's own result, so a restart that wrote no result
    is visible whether or not systemctl reported a failure."""
    (node.root / TEXTFILE).mkdir(parents=True)
    series = 'homelab_host_unit_started_seconds{host="daniel-pi0",unit="nut-monitor.service"}'
    settled(node)
    record = node.applied()
    assert record["started"][NUT] > 1
    record["started"][NUT] = 1  # long before this run
    node.applied_path.write_text(json.dumps(record))
    node.write_dropin(NUT, "[Service]\nEnvironment=CHANGED=1\n")
    node.state["fail"] = [f"restart {NUT}"]

    assert node.run().returncode == 1

    line = next(
        line
        for line in (node.root / PROM).read_text().splitlines()
        if line.startswith(series)
    )
    assert int(line.rsplit(" ", 1)[1]) > 1, "the failed restart moved the time on"


# The windowed exemption.


def test_a_windowed_unit_is_never_reset_started_or_restarted_and_leaves_the_queue(node):
    node.unit("k3s.service", active="activating", enabled="enabled", policy="windowed")
    settled(node)
    node.write_dropin("k3s.service", "[Service]\nEnvironment=CHANGED=1\n")
    node.queue("k3s.service")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert names(node, "k3s.service") == []
    assert node.pending() == []


def test_step_2_skips_a_linked_windowed_unit_that_is_not_active(node):
    node.unit("k3s.service", active="activating", linked=True, policy="windowed")

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert names(node, "k3s.service") == []


# The existence gate.


def test_a_failed_secrets_step_on_a_fresh_host_skips_the_dependent_and_queues_it(node):
    node.state["fail"] = [SECRETS_RESTART]

    first = node.run()

    assert first.returncode == 1
    assert names(node, NUT) == []
    assert node.pending() == [NUT]
    assert "secrets_inputs_sha256" not in node.applied()

    # The next run writes the output; no hash changed, and the queue alone restarts the unit.
    node.state["fail"] = []
    second = node.run()

    assert second.returncode == 0, second.stderr
    assert names(node, NUT) == [["reset-failed", NUT], ["restart", NUT]]


def test_step_2_does_not_start_a_linked_unit_whose_output_is_missing(node):
    node.secrets(
        outputs=[
            {
                "destination": "app/env",
                "persist": False,
                "dependents": ["homelab-app.service"],
            }
        ]
    )
    node.unit("homelab-app.service", linked=True)
    node.state["effects"] = {}
    settled_run = node.run()
    assert settled_run.returncode == 1
    assert names(node, "homelab-app.service") == []
    assert node.pending() == ["homelab-app.service"]

    node.output_file("app/env")
    result = node.run()

    assert result.returncode == 0, result.stderr
    assert names(node, "homelab-app.service") == [
        ["reset-failed", "homelab-app.service"],
        ["restart", "homelab-app.service"],
    ]


# Legacy entries wait for the secrets.


def test_legacy_entries_wait_for_a_credential_and_retire_once_it_exists(node):
    node.secrets(
        outputs=[{"destination": UPSMON, "persist": True, "dependents": [NUT]}],
        credentials=["kuma_push_token"],
    )
    node.manifest["legacy"].append({"path": "/usr/local/bin/old"})
    (node.root / "usr/local/bin").mkdir(parents=True)
    (node.root / "usr/local/bin/old").write_text("")

    held = node.run()

    assert held.returncode == 1
    assert node.applied()["retired"] == []
    assert (node.root / "usr/local/bin/old").exists()

    node.credential("kuma_push_token")
    released = node.run()

    assert released.returncode == 0, released.stderr
    assert len(node.applied()["retired"]) == 1
    assert not (node.root / "usr/local/bin/old").exists()


def test_a_secrets_json_reconcile_cannot_read_fails_the_run_and_keeps_the_legacy_entries(
    node,
):
    (node.root / "usr/lib/homelab/secrets.json").write_text("not json")
    node.manifest["legacy"].append({"path": "/usr/local/bin/old"})

    result = node.run()

    assert result.returncode == 1
    assert node.applied()["retired"] == []


def test_a_new_user_exists_before_the_secrets_step_writes_an_output_it_owns(node):
    """An output's owner or group can be a user the same package version declares."""
    node.manifest["reconcilers"] = ["users"]
    node.manifest["users"] = {
        "users": [
            {
                "name": "ctl",
                "uid": 905,
                "gid": 905,
                "home": "/var/lib/ctl",
                "shell": "/usr/sbin/nologin",
                "comment": "controller",
            }
        ]
    }
    node.state["sysusers"] = {"creates": {"ctl": 905}}

    settled(node)

    order = [
        call["argv"][0]
        for call in node.calls()
        if call["argv"][0] == "systemd-sysusers"
        or call["argv"][:3] == ["systemctl", "restart", SECRETS_UNIT]
    ]
    assert order == ["systemd-sysusers", "systemctl"], order

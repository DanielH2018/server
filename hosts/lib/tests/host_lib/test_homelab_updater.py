"""`hosts/lib/homelab-updater`'s verdicts, holds and `--clear-hold` levers, against stubs.

Each case is a pair: the run the design asks for,
and the same run with the stub answering the other way. `_updater_host.py` is the fake host,
and `test_homelab_updater_fetch.py` holds the fetch, install and textfile cases.

Run: uv run pytest hosts/lib/tests/host_lib/test_homelab_updater.py
"""

import pytest
from _updater_host import EARLIER, NOW, V1, V2, V3, Host
from _updater_host import reconcile_ok as _ok


# Common path.


def test_a_reconciled_host_on_the_common_path_reports_success_without_reconcile(host):
    host.with_tools()

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.reconciles() == 0
    assert host.installs() == []
    metrics = host.metrics()
    assert _ok(metrics) == "1"
    assert metrics["homelab_host_applied_info"] == (
        f'{{host="daniel-pi0",sha="aaaaaaaaaaaa",version="{V1}"}} 1'
    )
    assert metrics["homelab_host_update_success_timestamp_seconds"].endswith(f" {NOW}")
    assert host.last_success.read_text().strip() == NOW
    assert not host.hold.exists()


def test_a_failed_record_without_a_hold_starts_reconcile_and_a_second_failure_holds(
    host,
):
    host.succeeded_before()
    host.reconciled_at(V1, ok=False, earlier_ok="0.99+gcccccccccccc")
    host.state["reconcile"] = "fail"

    result = host.run()

    assert result.returncode == 1
    assert host.reconciles() == 1
    assert host.hold.read_text() == f"homelab-updater {V1}\nhomelab-daniel-pi0 {V1}\n"
    metrics = host.metrics()
    assert _ok(metrics) == "0"
    assert 'sha="cccccccccccc"' in metrics["homelab_host_applied_info"]
    assert metrics["homelab_host_update_success_timestamp_seconds"].endswith(
        f" {EARLIER}"
    )


# A failed reconcile holds the host.


def test_a_failed_reconcile_after_an_install_holds_and_advances_nothing(host):
    host.succeeded_before()
    host.publish(V2)
    host.state["reconcile"] = "fail"

    result = host.run()

    assert result.returncode == 1
    assert [call[-2:] for call in host.installs()] == [
        ["homelab-updater", "homelab-daniel-pi0"]
    ]
    assert host.hold.exists()
    metrics = host.metrics()
    assert _ok(metrics) == "0"
    assert f'version="{V1}"' in metrics["homelab_host_applied_info"]
    assert metrics["homelab_host_update_success_timestamp_seconds"].endswith(
        f" {EARLIER}"
    )
    assert host.last_success.read_text().strip() == EARLIER


UPDATER_LOG = "/var/log/pi-health/updater.log"


def _held(host: Host) -> None:
    host.state_dir.mkdir(parents=True)
    host.hold.write_text("held\n")


def test_a_held_hosts_line_is_also_appended_to_the_log_file(host):
    _held(host)
    log = host.root / UPDATER_LOG.lstrip("/")
    log.parent.mkdir(parents=True)
    log.write_text("an earlier line\n")

    result = host.run(log=UPDATER_LOG)

    assert result.returncode == 0, result.stderr
    earlier, line = log.read_text().splitlines()
    assert earlier == "an earlier line"
    # A timestamp leads, because homelab-log-forwarder takes each line's time from it.
    assert line.startswith(
        "2026-10-13T12:00:00+00:00 daniel-pi0 homelab-updater: held since"
    )
    assert line.split(" ", 2)[2] in result.stderr


def test_a_host_killed_after_its_install_runs_reconcile_on_the_next_common_path(host):
    # The install landed V2 and the run died before step 7, so the record still names V1.
    host.state["installed"] = {
        "homelab-updater": ["ii ", V2],
        "homelab-daniel-pi0": ["ii ", V2],
    }
    host.publish(V2)
    host.state["reconcile"] = "fail"

    result = host.run()

    assert result.returncode == 1
    assert host.installs() == []
    assert host.reconciles() == 1
    assert _ok(host.metrics()) == "0"
    assert host.hold.exists()


# A newer host package goes past the hold, once per version.


def _held_on_v2(host: Host) -> None:
    """V2 was installed over V1 and did not reconcile."""
    host.succeeded_before()
    host.publish(V2)
    host.state["reconcile"] = "fail"
    assert host.run().returncode == 1
    assert _names(host, V2)


def _names(host: Host, version: str) -> bool:
    return (
        host.hold.read_text()
        == f"homelab-updater {version}\nhomelab-daniel-pi0 {version}\n"
    )


def test_a_held_host_installs_a_newer_version_and_clears_the_hold_when_it_reconciles(
    host,
):
    _held_on_v2(host)
    host.publish(V3)
    host.state["reconcile"] = "ok"

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.state["installed"]["homelab-daniel-pi0"] == ["ii ", V3]
    assert not host.hold.exists()
    assert _ok(host.metrics()) == "1"


def test_a_held_host_never_retries_the_version_that_failed(host):
    _held_on_v2(host)
    host.state["reconcile"] = "ok"

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert (host.installs(), host.reconciles()) == ([], 0)
    assert _names(host, V2)
    assert _ok(host.metrics()) == "0"


def test_a_newer_version_whose_install_failed_is_not_tried_again(host):
    _held_on_v2(host)
    host.publish(V3)
    host.state["install_failures"] = 1
    host.state["install_output"] = "E: Could not get lock"

    assert host.run().returncode == 1
    assert host.reconciles() == 0
    # A rerun of reconcile on V2 leaves V3 named, though dpkg still holds V2.
    assert host.run("--clear-hold").returncode == 1
    assert _names(host, V3)

    host.run()

    assert host.installs() == []


def test_a_newer_shared_package_alone_does_not_go_past_the_hold(host):
    _held_on_v2(host)
    host.with_tools(installed=V1, published=V3)
    host.state["repo"]["homelab-updater"] = [V3]

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert (host.installs(), host.reconciles()) == ([], 0)


@pytest.mark.parametrize(
    "hold",
    [
        "held\n",
        "",
        f"homelab-updater {V1}\nhomelab-daniel-pi0 {V1}\nleave this held\n",
        f"homelab-updater {V1}\nhomelab-daniel-pi0 -\n",
        f"homelab-daniel-pi0 {V1}\n",
    ],
)
def test_a_hold_the_updater_did_not_write_stays_whatever_is_published(host, hold):
    host.succeeded_before()
    host.hold.write_text(hold)
    host.publish(V3)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.calls("apt-get") == []
    assert host.hold.read_text() == hold


def test_a_held_host_with_an_interrupted_dpkg_stays_held(host):
    _held_on_v2(host)
    host.publish(V3)
    host.state["audit"] = "The following packages are only half configured"

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.calls("apt-get") == []
    assert ["dpkg", "--configure", "-a"] not in host.calls("dpkg")


# Both --clear-hold levers.


def _held_on_a_failed_restart(host: Host) -> None:
    host.succeeded_before()
    host.reconciled_at(V1, ok=False)
    host.hold.write_text(f"homelab-updater {V1}\nhomelab-daniel-pi0 {V1}\n")


def test_clear_hold_reruns_reconcile_and_clears_the_hold_when_it_passes(host):
    _held_on_a_failed_restart(host)

    result = host.run("--clear-hold")

    assert result.returncode == 0, result.stderr
    # The stub's start is the rerun that retries the failed restart; an empty diff would skip it.
    assert host.reconciles() == 1
    assert not host.hold.exists()
    assert _ok(host.metrics()) == "1"


def test_clear_hold_keeps_the_hold_and_installs_nothing_while_reconcile_fails(host):
    _held_on_a_failed_restart(host)
    host.publish(V2)
    host.state["reconcile"] = "fail"

    result = host.run("--clear-hold")

    assert result.returncode == 1
    assert host.reconciles() == 1
    assert host.calls("apt-get") == []
    assert host.hold.exists()
    assert _ok(host.metrics()) == "0"


def test_install_newest_installs_the_fix_and_clears_the_hold_when_reconcile_passes(
    host,
):
    _held_on_a_failed_restart(host)
    host.publish(V2)

    result = host.run("--clear-hold", "--install-newest")

    assert result.returncode == 0, result.stderr
    assert host.state["installed"]["homelab-daniel-pi0"] == ["ii ", V2]
    assert host.reconciles() == 1
    assert not host.hold.exists()
    assert f'version="{V2}"' in host.metrics()["homelab_host_applied_info"]


# A homelab package beyond the two (homelab-tools).


def test_an_installed_shared_package_with_a_newer_one_published_is_named(host):
    host.with_tools(installed=V1, published=V2)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert [call[-3:] for call in host.installs()] == [
        ["homelab-updater", "homelab-daniel-pi0", "homelab-tools"]
    ]
    assert host.state["installed"]["homelab-tools"] == ["ii ", V2]
    assert host.installed_rows() == [
        f'{{host="daniel-pi0",package="homelab-daniel-pi0",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
        f'{{host="daniel-pi0",package="homelab-updater",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
        f'{{host="daniel-pi0",package="homelab-tools",sha="bbbbbbbbbbbb",version="{V2}"}} 1',
    ]


def test_a_half_installed_shared_package_reports_no_installed_version(host):
    host.with_tools()
    host.state["installed"]["homelab-tools"] = ["iU ", V1]
    host.state_dir.mkdir(parents=True)
    host.hold.write_text("held\n")

    host.run()

    assert host.installed_rows() == [
        f'{{host="daniel-pi0",package="homelab-daniel-pi0",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
        f'{{host="daniel-pi0",package="homelab-updater",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
    ]


def test_a_half_installed_shared_package_is_reinstalled(host):
    host.with_tools()
    host.state["installed"]["homelab-tools"] = ["iU ", V1]

    host.run()

    assert [call[-1] for call in host.installs()] == ["homelab-tools"]
    assert "--reinstall" in host.installs()[0]


# A package that is not "ii ".


@pytest.mark.parametrize(("status", "reinstalled"), [("iU ", True), ("ii ", False)])
def test_a_half_installed_package_is_reinstalled(host, status, reinstalled):
    host.state["installed"]["homelab-daniel-pi0"] = [status, V1]

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert _ok(host.metrics()) == "1"
    reinstalls = [call for call in host.installs() if "--reinstall" in call]
    assert bool(reinstalls) is reinstalled
    # An "ii " package is on the common path, where a reconciled record needs no reconcile.
    assert host.reconciles() == int(reinstalled)
    if reinstalled:
        assert reinstalls[0][-1] == "homelab-daniel-pi0"

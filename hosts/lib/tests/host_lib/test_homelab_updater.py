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
    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.reconciles() == 0
    assert host.installs() == []
    metrics = host.metrics()
    assert _ok(metrics) == "1"
    assert metrics["homelab_host_applied_info"] == (
        f'{{host="daniel-pi",sha="aaaaaaaaaaaa",version="{V1}"}} 1'
    )
    assert metrics["homelab_host_update_success_timestamp_seconds"].endswith(f" {NOW}")
    assert host.last_success.read_text().strip() == NOW
    assert not host.hold.exists()


def test_a_record_naming_other_versions_starts_reconcile_before_any_metric(host):
    host.reconciled_at(V2)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.reconciles() == 1
    assert _ok(host.metrics()) == "1"


def test_a_failed_record_without_a_hold_starts_reconcile_and_a_second_failure_holds(
    host,
):
    host.succeeded_before()
    host.reconciled_at(V1, ok=False, earlier_ok="0.99+gcccccccccccc")
    host.state["reconcile"] = "fail"

    result = host.run()

    assert result.returncode == 1
    assert host.reconciles() == 1
    assert host.hold.read_text() == f"homelab-updater {V1}\nhomelab-daniel-pi {V1}\n"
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
        ["homelab-updater", "homelab-daniel-pi"]
    ]
    assert host.hold.exists()
    metrics = host.metrics()
    assert _ok(metrics) == "0"
    assert f'version="{V1}"' in metrics["homelab_host_applied_info"]
    assert metrics["homelab_host_update_success_timestamp_seconds"].endswith(
        f" {EARLIER}"
    )
    assert host.last_success.read_text().strip() == EARLIER


def test_a_passing_reconcile_after_an_install_advances_the_applied_version(host):
    host.publish(V2)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert f'version="{V2}"' in host.metrics()["homelab_host_applied_info"]
    assert not host.hold.exists()


def test_a_held_host_installs_nothing_and_reports_reconcile_ok_0(host):
    host.state_dir.mkdir(parents=True)
    host.hold.write_text("held\n")
    host.publish(V2)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.installs() == []
    assert host.reconciles() == 0
    assert host.calls("apt-get") == []
    assert _ok(host.metrics()) == "0"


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
        "2026-10-13T12:00:00+00:00 daniel-pi homelab-updater: held since"
    )
    assert line.split(" ", 2)[2] in result.stderr


def test_a_log_file_that_cannot_be_opened_leaves_the_exit_and_the_stderr_line(host):
    _held(host)
    (host.root / UPDATER_LOG.lstrip("/")).mkdir(parents=True)

    result = host.run(log=UPDATER_LOG)

    assert result.returncode == 0, result.stderr
    lines = result.stderr.splitlines()
    assert len(lines) == 1 and lines[0].startswith("homelab-updater: held since"), lines


def test_a_host_killed_after_its_install_runs_reconcile_on_the_next_common_path(host):
    # The install landed V2 and the run died before step 7, so the record still names V1.
    host.state["installed"] = {
        "homelab-updater": ["ii ", V2],
        "homelab-daniel-pi": ["ii ", V2],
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
        == f"homelab-updater {version}\nhomelab-daniel-pi {version}\n"
    )


def test_a_held_host_installs_a_newer_version_and_clears_the_hold_when_it_reconciles(
    host,
):
    _held_on_v2(host)
    host.publish(V3)
    host.state["reconcile"] = "ok"

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.state["installed"]["homelab-daniel-pi"] == ["ii ", V3]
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


def test_a_newer_version_that_fails_too_is_tried_once_and_the_hold_says_so(host):
    _held_on_v2(host)
    host.publish(V3)

    second = host.run()

    assert second.returncode == 1
    assert f"{V3} did not reconcile either, after {V2} failed" in second.stderr
    assert _names(host, V3)
    assert _ok(host.metrics()) == "0"

    third = host.run()

    assert third.returncode == 0, third.stderr
    assert (host.installs(), host.reconciles()) == ([], 0)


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


def test_a_hand_downgrade_does_not_bring_the_failed_version_back(host):
    _held_on_v2(host)
    host.state["installed"]["homelab-daniel-pi"] = ["ii ", V1]

    host.run()

    assert host.installs() == []


@pytest.mark.parametrize(
    "hold",
    [
        "held\n",
        "",
        f"homelab-updater {V1}\nhomelab-daniel-pi {V1}\nleave this held\n",
        f"homelab-updater {V1}\nhomelab-daniel-pi -\n",
        f"homelab-daniel-pi {V1}\n",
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


def test_a_failed_fetch_on_a_held_host_keeps_the_hold_and_its_metric(host):
    _held_on_v2(host)
    host.publish(V3)
    host.prom.unlink()
    host.state["update_exit"] = 100

    assert host.run().returncode == 1
    assert _names(host, V2)
    assert _ok(host.metrics()) == "0"


# Both --clear-hold levers.


def _held_on_a_failed_restart(host: Host) -> None:
    host.succeeded_before()
    host.reconciled_at(V1, ok=False)
    host.hold.write_text(f"homelab-updater {V1}\nhomelab-daniel-pi {V1}\n")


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
    assert host.state["installed"]["homelab-daniel-pi"] == ["ii ", V2]
    assert host.reconciles() == 1
    assert not host.hold.exists()
    assert f'version="{V2}"' in host.metrics()["homelab_host_applied_info"]


def test_install_newest_writes_the_hold_again_when_reconcile_fails(host):
    _held_on_a_failed_restart(host)
    host.publish(V2)
    host.state["reconcile"] = "fail"

    result = host.run("--clear-hold", "--install-newest")

    assert result.returncode == 1
    assert host.state["installed"]["homelab-daniel-pi"] == ["ii ", V2]
    assert host.hold.read_text() == f"homelab-updater {V2}\nhomelab-daniel-pi {V2}\n"


def test_an_unknown_argument_is_a_usage_error(host):
    assert host.run("--clear").returncode == 64
    assert [call[0] for call in host.calls()] == ["hostname"]


# A homelab package beyond the two (homelab-tools).


def test_an_installed_shared_package_with_a_newer_one_published_is_named(host):
    host.with_tools(installed=V1, published=V2)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert [call[-3:] for call in host.installs()] == [
        ["homelab-updater", "homelab-daniel-pi", "homelab-tools"]
    ]
    assert host.state["installed"]["homelab-tools"] == ["ii ", V2]
    assert host.installed_rows() == [
        f'{{host="daniel-pi",package="homelab-daniel-pi",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
        f'{{host="daniel-pi",package="homelab-updater",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
        f'{{host="daniel-pi",package="homelab-tools",sha="bbbbbbbbbbbb",version="{V2}"}} 1',
    ]


def test_a_half_installed_shared_package_reports_no_installed_version(host):
    host.with_tools()
    host.state["installed"]["homelab-tools"] = ["iU ", V1]
    host.state_dir.mkdir(parents=True)
    host.hold.write_text("held\n")

    host.run()

    assert host.installed_rows() == [
        f'{{host="daniel-pi",package="homelab-daniel-pi",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
        f'{{host="daniel-pi",package="homelab-updater",sha="aaaaaaaaaaaa",version="{V1}"}} 1',
    ]


def test_an_installed_shared_package_with_nothing_newer_is_not_named(host):
    host.with_tools(installed=V1, published=V1)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.installs() == []


def test_an_installed_homelab_package_the_list_does_not_name_is_left_alone(host):
    host.with_tools(installed=V1)
    del host.state["repo"]["homelab-tools"]

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.installs() == []


def test_a_newer_shared_package_alone_triggers_the_install(host):
    # The two named packages are current, so only the shared one's candidate asks for step 5.
    host.with_tools(installed=V1, published=V2)
    host.reconciled_at(V1)

    host.run()

    assert len(host.installs()) == 1


def test_a_half_installed_shared_package_is_reinstalled(host):
    host.with_tools()
    host.state["installed"]["homelab-tools"] = ["iU ", V1]

    host.run()

    assert [call[-1] for call in host.installs()] == ["homelab-tools"]
    assert "--reinstall" in host.installs()[0]


# A package that is not "ii ".


@pytest.mark.parametrize(("status", "reinstalled"), [("iU ", True), ("ii ", False)])
def test_a_half_installed_package_is_reinstalled(host, status, reinstalled):
    host.state["installed"]["homelab-daniel-pi"] = [status, V1]

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert _ok(host.metrics()) == "1"
    reinstalls = [call for call in host.installs() if "--reinstall" in call]
    assert bool(reinstalls) is reinstalled
    # An "ii " package is on the common path, where a reconciled record needs no reconcile.
    assert host.reconciles() == int(reinstalled)
    if reinstalled:
        assert reinstalls[0][-1] == "homelab-daniel-pi"


@pytest.mark.parametrize(
    ("args", "held"),
    [(["--clear-hold", "--install-newest"], False), (["--clear-hold"], True)],
)
def test_install_newest_removes_the_hold_before_its_fetch(host, args, held):
    # --clear-hold alone fetches nothing and keeps a hold reconcile does not clear.
    _held_on_a_failed_restart(host)
    host.hold.write_text("stale\n")
    host.state["update_exit"] = 100
    host.state["reconcile"] = "fail"

    result = host.run(*args)

    assert result.returncode == 1
    assert host.hold.exists() is held
    if held:
        # --clear-hold reran reconcile, fetched nothing, and rewrote the hold it failed.
        assert host.reconciles() == 1
        assert host.calls("apt-get") == []
        assert (
            host.hold.read_text() == f"homelab-updater {V1}\nhomelab-daniel-pi {V1}\n"
        )
        assert _ok(host.metrics()) == "0"
    else:
        assert host.reconciles() == 0
        assert "--error-on=any" in host.calls("apt-get")[0]

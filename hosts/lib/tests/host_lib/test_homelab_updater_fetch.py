"""`hosts/lib/homelab-updater`'s fetch, install, textfile and `dpkg --audit` cases, against stubs.

Each case is a red and green pair.
`_updater_host.py` is the fake host.

Run: uv run pytest hosts/lib/tests/host_lib/test_homelab_updater_fetch.py
"""

import os
import stat

import pytest
from _updater_host import EARLIER, V1, V2, Host


# Nothing found never reads as nothing newer.


@pytest.mark.parametrize(
    ("repo", "fails"),
    [
        (None, True),
        ({"homelab-updater": [V1]}, True),
        ({"homelab-updater": [V1], "homelab-daniel-pi0": [V1]}, False),
    ],
    ids=["no-list", "no-host-stanza", "both-stanzas"],
)
def test_a_list_without_both_packages_exits_non_zero_and_writes_nothing(
    host, repo, fails
):
    host.succeeded_before()
    host.state["repo"] = repo

    result = host.run()

    assert result.returncode == (1 if fails else 0), result.stderr
    # The run reached step 4: it fetched, then read the list it fetched.
    assert ["apt-get", "indextargets"] == host.calls("apt-get")[1][:2]
    assert "--error-on=any" in host.calls("apt-get")[0]
    assert (
        "names no homelab-updater or no homelab-daniel-pi0" in result.stderr
    ) is fails
    assert host.prom.exists() is not fails
    assert (host.last_success.read_text().strip() == EARLIER) is fails


# A failed fetch over a list an earlier good fetch left.


@pytest.mark.parametrize(("update_exit", "fails"), [(100, True), (0, False)])
def test_a_failed_homelab_fetch_exits_non_zero_with_no_metric_and_no_hold(
    host, update_exit, fails
):
    host.run()  # The earlier good fetch writes the list.
    host.prom.unlink()
    host.succeeded_before()
    host.state["update_exit"] = update_exit
    host.reconciled_at(V2)

    result = host.run()

    assert (result.returncode != 0) is fails
    assert host.prom.exists() is not fails
    assert not host.hold.exists()
    assert (host.last_success.read_text().strip() == EARLIER) is fails


# Only a dependency failure earns the full apt-get update.


def _full_updates(host: Host) -> int:
    return sum(call == ["apt-get", "update"] for call in host.calls("apt-get"))


@pytest.mark.parametrize(
    ("output", "full_updates"),
    [
        (
            "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 7",
            0,
        ),
        ("E: Sub-process /usr/bin/dpkg returned an error code (1)", 0),
        ("homelab-daniel-pi0 : Depends: tree but it is not installable", 1),
        (
            "E: Unable to satisfy dependencies. Reached two conflicting assignments:\n"
            "   1. homelab-daniel-box:amd64 is selected for install\n"
            "   2. homelab-daniel-box:amd64 Depends tree but none of the choices are installable",
            1,
        ),
        (
            "E: Failed to fetch http://ports.ubuntu.com/pool/main/t/tree/tree.deb  404",
            1,
        ),
        ("E: Packages need to be removed but remove is disabled.", 1),
    ],
    ids=[
        "lock-timeout",
        "dpkg-error",
        "unresolved-depends",
        "unresolved-depends-apt-3",
        "fetch-failure",
        "removal-refused",
    ],
)
def test_only_a_dependency_failure_earns_the_full_update(host, output, full_updates):
    host.publish(V2)
    host.state["install_failures"] = 2
    host.state["install_output"] = output

    result = host.run()

    assert _full_updates(host) == full_updates
    assert len(host.installs()) == (3 if full_updates else 1)
    assert ("not on a dependency" in result.stderr) is (full_updates == 0)
    # A run that spent nothing keeps the day's full update for a dependency failure.
    assert host.state_dir.joinpath("full-update").exists() is bool(full_updates)


def test_the_step_6_retries_wait_for_no_lock(host):
    host.publish(V2)
    host.state["install_failures"] = 2

    assert host.run().returncode == 0
    first, *retries = host.installs()
    assert "DPkg::Lock::Timeout=600" in first
    assert len(retries) == 2
    assert all("DPkg::Lock::Timeout=0" in retry for retry in retries)


# Step 5 resolves against the homelab source alone; the Ubuntu lists are a fallback.

HOMELAB_SOURCE = (
    "Dir::Etc::sourcelist=sources.list.d/homelab.sources",
    "Dir::Etc::sourceparts=-",
    "Dir::Cache::pkgcache=",
    "Dir::Cache::srcpkgcache=",
)
RESTRICTED = (*HOMELAB_SOURCE, "--no-remove")


def test_the_first_install_reads_the_homelab_source_alone_and_removes_nothing(host):
    host.publish(V2)

    assert host.run().returncode == 0
    update, indextargets, install = host.calls("apt-get")
    assert (update[1], indextargets[1]) == ("update", "indextargets")
    assert all(option in update for option in HOMELAB_SOURCE)
    assert all(option in indextargets for option in HOMELAB_SOURCE)
    assert all(option in install for option in RESTRICTED)


def test_a_dependency_failure_retries_over_every_source_before_a_full_update(host):
    host.publish(V2)
    host.state["install_failures"] = 1
    host.state["install_output"] = (
        "homelab-daniel-pi0 : Depends: tree but it is not installable"
    )

    assert host.run().returncode == 0
    restricted, everywhere = host.installs()
    assert all(option in restricted for option in RESTRICTED)
    assert not any(option in everywhere for option in RESTRICTED)
    assert _full_updates(host) == 0
    assert not host.state_dir.joinpath("full-update").exists()


# The textfile directory.


def test_the_metrics_file_is_written_mode_0644(host):
    # A bare mktemp file is 0600, which the exporter's user cannot read.
    umask = os.umask(0o077)
    try:
        host.run()
    finally:
        os.umask(umask)

    assert stat.S_IMODE(host.prom.stat().st_mode) == 0o644
    assert [path.name for path in host.textfile.iterdir()] == ["homelab_host.prom"]


def test_the_verify_count_is_the_line_count_of_dpkg_verify(host):
    host.state["verify"] = "??5?????? c /usr/lib/homelab/homelab-updater\nmissing /x\n"

    host.run()

    assert host.metrics()["homelab_host_verify_mismatches"].endswith(" 2")


# Step 2: dpkg --audit.


def test_a_package_dpkg_audit_lists_is_configured_and_reconciled(host):
    host.state["audit"] = "The following packages are only half configured\n"

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert ["dpkg", "--configure", "-a"] in host.calls("dpkg")
    assert host.reconciles() == 1


@pytest.mark.parametrize(
    ("output", "code"),
    [
        (
            "dpkg: error: dpkg frontend lock was locked by another process with pid 7\n",
            75,
        ),
        ("dpkg: error processing package homelab-daniel-pi0 (--configure)\n", 1),
    ],
)
def test_a_held_frontend_lock_exits_75_and_writes_nothing(host, output, code):
    host.state["audit"] = "The following packages are only half configured\n"
    host.state["configure_exit"] = 2
    host.state["configure_output"] = output

    result = host.run()

    assert result.returncode == code
    assert not host.prom.exists()
    assert host.calls("apt-get") == []


# The candidate pick forks no dpkg per published version.

# The highest builder version sits in the middle, so neither the first nor the last row wins.
MANY = [f"0.{n}+g{n:012x}" for n in (*range(1, 75), 150, *range(75, 150))]


def _compares(host: Host) -> int:
    return sum(call[1] == "--compare-versions" for call in host.calls("dpkg"))


def test_the_highest_of_many_published_versions_costs_a_handful_of_dpkg_compares(
    host,
):
    host.state["installed"]["homelab-daniel-pi0"] = ["ii ", "0.149+g000000000095"]
    host.state["repo"] = {"homelab-updater": MANY, "homelab-daniel-pi0": MANY}

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert len(host.installs()) == 1
    assert _compares(host) <= 4

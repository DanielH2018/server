"""`hosts/bootstrap-host.sh` steps 4 to 7 on a fake host: the Pi purge, the local build from a clone,
online and from the offline kit, and the integrity-scans baselines.

Run: uv run pytest hosts/lib/tests/bootstrap/test_bootstrap_host_steps.py
"""

from pathlib import Path

import pytest
from _bootstrap_host import AGENT_ENV, NFPM_ARCHIVE, FakeHost, stocked_server


def test_ubuntus_first_updates_end_before_the_first_apt_call(tmp_path):
    host = FakeHost(tmp_path)
    running = tmp_path / "apt-daily.running"
    running.touch()
    host._stub(
        "systemctl",
        f'[ "$1 $5" = "show apt-daily.service" ] && [ -e {running} ] && echo activating\n'
        "[ $1 != is-failed ]",
    )
    host._stub("sleep", f'rm {running}; echo "sleep $*" >> {host.log}')
    host._stub(
        "apt-get",
        f'echo "apt-get $1 $(cat "$APT_CONFIG")" >> {host.log}\n'
        'if [ "$1" = download ]; then : > "$2_0_amd64.deb"; fi',
    )

    result = host.run("daniel-pi0")

    assert result.returncode == 0, result.stderr
    waits = ("cloud-init", "sleep", "apt-get")
    calls = [c for c in host.commands() if c.startswith(waits)]
    assert calls[:2] == ["cloud-init status --wait", "sleep 5"]
    # A job that starts later is waited for by apt itself, in every call.
    assert len(calls) > 2
    assert all(c.endswith('DPkg::Lock::Timeout "3600";') for c in calls[2:])


def test_the_pi_purges_only_what_is_installed(tmp_path):
    host = FakeHost(tmp_path)
    host._stub(
        "dpkg-query",
        "case $3 in snapd|fwupd|appstream) echo 'install ok installed' ;; *) exit 1 ;; esac",
    )
    host._stub("systemctl", f'echo "systemctl $*" >> {host.log}; [ "$1" != is-failed ]')

    result = host.run("daniel-pi0")

    assert result.returncode == 0, result.stderr
    purge = [call for call in host.apt_calls() if call.startswith("purge")]
    assert purge == ["purge -y --autoremove snapd fwupd appstream"]
    assert not (host.root / "installer.runs").exists()


def _pi_with_units(host: FakeHost, is_enabled: str, is_active: int) -> None:
    """Make every unit on `host` print `is_enabled` and exit `is_active` from `is-active`."""
    host._stub(
        "systemctl",
        f'echo "systemctl $*" >> {host.log}\n'
        f"case $1 in is-enabled) echo {is_enabled} ;; is-active) exit {is_active} ;; "
        "is-failed) exit 1 ;; esac",
    )


@pytest.mark.parametrize("unit", ["rsyslog.service", "wpa_supplicant.service"])
def test_a_fresh_pi_disables_masks_and_stops_rsyslog_and_wpa_supplicant_in_step_4(
    tmp_path, unit
):
    host = FakeHost(tmp_path)
    _pi_with_units(host, "enabled", 0)

    result = host.run("daniel-pi0", "--until", "4")

    assert result.returncode == 0, result.stderr
    writes = [
        c
        for c in host.commands()
        if c.endswith(unit) and c.split()[1] in {"disable", "mask", "stop"}
    ]
    assert writes == [
        f"systemctl disable {unit}",
        f"systemctl mask {unit}",
        f"systemctl stop {unit}",
    ]


def test_resolved_stays_up_until_the_last_apt_call_of_step_5(tmp_path):
    host = FakeHost(tmp_path)
    _pi_with_units(host, "enabled", 0)

    result = host.run("daniel-pi0", "--until", "6")

    assert result.returncode == 0, result.stderr
    commands = host.commands()
    last_apt = max(i for i, c in enumerate(commands) if c.startswith("apt-get"))
    resolved_writes = [
        i
        for i, c in enumerate(commands)
        if c
        in {
            "systemctl disable systemd-resolved.service",
            "systemctl stop systemd-resolved.service",
        }
    ]
    assert len(resolved_writes) == 2
    assert last_apt < min(resolved_writes)


def test_a_resolv_conf_still_linked_to_the_stub_stops_step_6(tmp_path):
    host = FakeHost(tmp_path)
    _pi_with_units(host, "enabled", 0)
    (host.root / "etc").mkdir()
    (host.root / "etc/resolv.conf").symlink_to(
        "../run/systemd/resolve/stub-resolv.conf"
    )

    result = host.run("daniel-pi0", "--until", "6")

    assert result.returncode == 1
    assert "/etc/resolv.conf is still a symlink" in result.stderr
    assert not [c for c in host.commands() if "systemd-resolved" in c]


def test_a_cluster_node_keeps_rsyslog_and_wpa_supplicant_and_stops_resolved(tmp_path):
    host = stocked_server(tmp_path)

    result = host.run("daniel-server", "--offline", str(host.kit), **AGENT_ENV)

    assert result.returncode == 0, result.stderr
    commands = host.commands()
    assert not [c for c in commands if "rsyslog" in c or "wpa_supplicant" in c]
    assert "systemctl stop systemd-resolved.service" in commands


def test_the_online_local_build_asks_the_anchor_and_a_refusal_installs_nothing(
    tmp_path,
):
    host = FakeHost(tmp_path, hostname="daniel-box")
    host.stock_kit()
    clone = host.clone(tmp_path)
    # Online, install.sh and the archives come through the curl stub from the same directory.

    result = host.run("daniel-box", "--local-build", str(clone), ANCHOR_EXIT="1")

    assert result.returncode == 1
    assert "not a green first-parent commit of master" in result.stderr
    assert "bootstrap_anchor.py" in (host.root / "uv.calls").read_text()
    installs = [c for c in host.apt_calls() if c.startswith("install")]
    assert installs == ["install -y --no-install-recommends gcc libc6-dev libyaml-dev"]


def _online_box_whose_nfpm_fetch_fails(
    tmp_path, failures: int
) -> tuple[FakeHost, Path]:
    host = FakeHost(tmp_path, hostname="daniel-box")
    host.stock_kit()
    requests = tmp_path / "nfpm.requests"
    host._stub(
        "curl",
        'for arg; do [ "$prev" = -o ] && dest=$arg; prev=$arg; url=$arg; done\n'
        f"case $url in *{NFPM_ARCHIVE})\n"
        f"    echo request >> {requests}\n"
        f'    [ "$(wc -l < {requests})" -gt {failures} ] || exit 22 ;;\n'
        "esac\n"
        f'cp "{host.kit}/${{url##*/}}" "$dest"',
    )
    host._stub("sleep", f'echo "sleep $*" >> {host.log}')
    return host, requests


def test_a_fetch_rides_out_a_five_minute_outage(tmp_path):
    host, requests = _online_box_whose_nfpm_fetch_fails(tmp_path, failures=10)

    result = host.run("daniel-box", "--local-build", str(host.clone(tmp_path)))

    assert result.returncode == 0, result.stderr
    assert len(requests.read_text().splitlines()) == 11
    waits = [c.split()[1] for c in host.commands() if c.startswith("sleep ")]
    assert sum(map(int, waits)) >= 300
    assert (host.root / "nfpm.versions").exists()


def test_a_kit_whose_nfpm_differs_from_its_pin_is_refused_naming_the_file(tmp_path):
    host = FakeHost(tmp_path, hostname="daniel-box")
    host.stock_kit()
    (host.kit / NFPM_ARCHIVE).write_bytes(b"not the pinned nfpm")
    clone = host.clone(tmp_path)

    result = host.run(
        "daniel-box", "--local-build", str(clone), "--offline", str(host.kit)
    )

    assert result.returncode == 1
    assert f"{NFPM_ARCHIVE} does not match its pinned sha256" in result.stderr
    assert [c for c in host.apt_calls() if c.startswith("install")] == []


SCANS = "rkhunter --propupd --nocolors", "aideinit -y -c /usr/lib/homelab/aide.conf"
MASK = "systemctl mask --now dailyaidecheck.timer"
PENDING_DIR = "var/lib/homelab/bootstrap"
RKHUNTER_DB, AIDE_DB = "var/lib/rkhunter/db/rkhunter.dat", "var/lib/aide/aide.db"


def _scans_host(tmp_path) -> FakeHost:
    """A Pi whose package ships both integrity-scans timers."""
    host = FakeHost(tmp_path)
    units = host.root / "usr/lib/systemd/system"
    units.mkdir(parents=True)
    for timer in ("rkhunter", "aide"):
        (units / f"homelab-{timer}-check.timer").touch()
    return host


def _touch(host: FakeHost, *paths: str) -> None:
    for path in paths:
        (host.root / path).parent.mkdir(parents=True, exist_ok=True)
        (host.root / path).touch()


def test_a_fresh_host_gets_both_baselines_and_the_masked_daily_aide_timer(tmp_path):
    host = _scans_host(tmp_path)

    result = host.run("daniel-pi0")

    assert result.returncode == 0, result.stderr
    commands = host.commands()
    assert [c for c in commands if c in SCANS] == list(SCANS)
    assert MASK in commands
    # A marker left behind would let a later lost database be rewritten with no refusal.
    assert list((host.root / PENDING_DIR).iterdir()) == []


def test_a_rerun_reads_the_mask_and_rewrites_neither_baseline(tmp_path):
    host = _scans_host(tmp_path)
    _touch(host, RKHUNTER_DB, AIDE_DB)
    host._stub(
        "systemctl",
        f'echo "systemctl $*" >> {host.log}\n'
        "case $1 in is-enabled) echo masked; exit 1 ;; is-failed) exit 1 ;; esac",
    )

    result = host.run("daniel-pi0")

    assert result.returncode == 0, result.stderr
    commands = host.commands()
    assert "systemctl is-enabled dailyaidecheck.timer" in commands
    assert not [c for c in commands if c in SCANS]
    assert MASK not in commands


@pytest.mark.parametrize(
    ("log", "database", "init"),
    [
        ("var/log/rkhunter.log.1", RKHUNTER_DB, SCANS[0]),
        ("var/log/aide/aideinit.log", AIDE_DB, SCANS[1]),
    ],
    ids=["rkhunter", "aide"],
)
def test_a_lost_database_on_a_host_that_had_one_is_refused_until_rebaseline(
    tmp_path, log, database, init
):
    host = _scans_host(tmp_path)
    # Only the database under test is missing.
    _touch(host, log, *({RKHUNTER_DB, AIDE_DB} - {database}))

    refused = host.run("daniel-pi0")
    forced = host.run("daniel-pi0", "--rebaseline")

    assert refused.returncode == 1
    assert f"/{database} is missing, but /{log} shows" in refused.stderr
    assert forced.returncode == 0, forced.stderr
    assert host.commands().count(init) == 1


def test_a_failed_first_aideinit_keeps_its_marker_so_the_rerun_resumes(tmp_path):
    host = _scans_host(tmp_path)
    _touch(host, RKHUNTER_DB)
    # aideinit writes its log while it runs, so a failure leaves the log and no database.
    aide_log = host.root / "var/log/aide/aideinit.log"
    host._stub(
        "aideinit",
        f'echo "aideinit $*" >> {host.log}; '
        f"mkdir -p {aide_log.parent}; touch {aide_log}; exit 1",
    )

    failed = host.run("daniel-pi0")
    marker_after_failure = (host.root / PENDING_DIR / "aide-baseline.pending").exists()
    masked_after_failure = MASK in host.commands()
    host._stub("aideinit", f'echo "aideinit $*" >> {host.log}')
    resumed = host.run("daniel-pi0")

    assert failed.returncode == 1
    assert "aideinit failed" in failed.stderr
    assert marker_after_failure and masked_after_failure
    assert resumed.returncode == 0, resumed.stderr
    assert host.commands().count(SCANS[1]) == 2
    # The refusal of a lost database reads this log.
    assert aide_log.exists()

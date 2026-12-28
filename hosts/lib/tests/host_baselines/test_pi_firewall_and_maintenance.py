"""The Pi's last three `initial_setup` subjects as packaged components.

`integrity-scans`, `accounting`, `host-maintenance` and `ssh-firewall`, with
the Pi package's own ufw rules, replace initial_setup's scans, accounting, maintenance crons and ufw
tasks on daniel-pi0. These tests hold what the move must keep: rkhunter runs without AIDE and
downloads nothing, the weekly reboot refuses after a failed validation, and reconcile adopts the
Pi's Ansible-era firewall rules in place. `test_shared_host_baseline.py` holds the timers, the
scans' credentials and the reboot's ping on every host.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_firewall_and_maintenance.py
"""

import datetime as dt
import json
import os
import re
from pathlib import Path

import pytest
from test_pi_sshd_apt_and_tuning import seeded_pi

from lib.estate import REPO_INVENTORY
from lib.proc_testing import fake_bin, run, write_exec
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode

LAN = "allow from {lan} to any port 22 proto tcp"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-pi0")


@pytest.fixture(scope="module")
def context() -> dict:
    return render_context(None, "daniel-pi0", inventory=REPO_INVENTORY)


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def test_the_package_ships_rkhunter_and_no_aide(package):
    """The package lists no aide-scan, so apt autoremove removes aide and aide-common."""
    assert "rkhunter" in package.depends
    assert {"aide", "aide-common"}.isdisjoint(package.depends)


def test_the_rkhunter_scan_downloads_no_data_files(package):
    # Debian's WEB_CMD="/bin/false" makes `rkhunter --update` fail on every run.
    unit = _text(package, "/usr/lib/systemd/system/homelab-rkhunter-check.service")
    assert "ExecStart=/usr/lib/homelab/rkhunter-check\n" in unit
    assert "--update" not in unit
    assert "WEB_CMD" not in _text(package, "/etc/rkhunter.conf.local")


def test_the_node_exporter_port_admits_only_its_two_callers(package, context):
    # fact: docs/hosts/pi-host-tuning-record.md#Host metrics
    hosts = context["hosts"]
    manifest = json.loads(_text(package, "/usr/lib/homelab/manifest.json"))
    specs = {r["spec"] for r in manifest["ufw"]["rules"] if "port 9100 " in r["spec"]}

    assert specs == {
        f"allow from {address} to any port 9100 proto tcp"
        for address in (
            hosts["daniel-box"]["server_ip"],
            hosts["daniel-box"]["k3s_node_wifi_standby_address"],
            hosts["daniel-server"]["server_ip"],
        )
    }


def slot_of(package: host_mode.Package, timer: str) -> dt.datetime:
    """The start of the slot the packaged `timer` names, on Sunday 2026-12-27."""
    text = _text(package, f"/usr/lib/systemd/system/{timer}")
    [(hour, minute)] = re.findall(
        r"^OnCalendar=Sun \*-\*-\* (\d\d):(\d\d):00(?: UTC)?$", text, re.M
    )
    return dt.datetime(2026, 12, 27, int(hour), int(minute), tzinfo=dt.UTC)


def slot_check(
    package: host_mode.Package,
    tmp_path: Path,
    timer: str,
    at: dt.datetime,
    *,
    synchronized: bool = True,
) -> tuple[Path, dict[str, str]]:
    """Install the package's slot check, and fake a host whose clock reads `at`.

    Returns:
        The directory to pass as HOMELAB_LIB_DIR, and the `fake_bin` stubs of the two queries.
    """
    lib_dir = tmp_path / "lib"
    for name in ("timer_slot.py", "weekly_window.py"):
        write_exec(lib_dir / name, _text(package, f"/usr/lib/homelab/{name}"))
    unit = _text(package, f"/usr/lib/systemd/system/{timer}")
    [calendar] = re.findall(r"^OnCalendar=(.+)$", unit, re.M)
    return lib_dir, {
        "systemctl": f'[ "$*" = "show -p TimersCalendar --value {timer}" ] || exit 1\n'
        f"echo '{{ OnCalendar={calendar} ; next_elapse=(null) }}'\n",
        "timedatectl": f"echo NTPSynchronized={'yes' if synchronized else 'no'}\n"
        f"echo 'TimeUSec={at:%a %Y-%m-%d %H:%M:%S} UTC'\n",
    }


def _reboot(
    package,
    tmp_path: Path,
    *,
    at: dt.datetime | None = None,
    synchronized: bool = True,
    validate_failed: bool = False,
    **replaced: str,
):
    """Run the packaged reboot script at `at`, by default the start of its slot.

    `replaced` maps the name of a stub to another body for it.
    """
    timer = "homelab-reboot.timer"
    lib_dir, queries = slot_check(
        package,
        tmp_path,
        timer,
        at or slot_of(package, timer),
        synchronized=synchronized,
    )
    root = tmp_path / "root"
    (root / "run/homelab").mkdir(parents=True)
    if validate_failed:
        (root / "run/homelab/validate-failed").touch()
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "healthchecks_ping_key").write_text("fixture-key")
    calls = tmp_path / "calls"
    stubs = fake_bin(
        tmp_path / "bin",
        curl=f'echo "curl $*" >> {calls}\n',
        shutdown=f'echo "shutdown $*" >> {calls}\n',
        **{**queries, **replaced},
    )
    script = _text(package, "/usr/lib/homelab/homelab-reboot").replace(
        "/sbin/shutdown", "shutdown"
    )
    result = run(
        [str(write_exec(tmp_path / "homelab-reboot", script))],
        env={
            **os.environ,
            "HOMELAB_ROOT": str(root),
            "HOMELAB_LIB_DIR": str(lib_dir),
            "CREDENTIALS_DIRECTORY": str(creds),
        },
        stub_bin=stubs,
    )
    return result, calls.read_text().splitlines() if calls.exists() else []


def test_the_weekly_reboot_refuses_while_reconcile_validation_failed(package, tmp_path):
    result, calls = _reboot(package, tmp_path, validate_failed=True)

    assert result.returncode == 1
    assert calls == []


def test_reconcile_adopts_the_pis_ansible_era_rules_and_deletes_the_stale_allows(
    package, tmp_path, context
):
    node = seeded_pi(package, tmp_path)
    lan = context["lan_subnet"]
    hosts = context["hosts"]
    metrics = "allow from {} to any port 9100 proto tcp"
    # The Pi's rules as the Ansible tasks wrote them, plus the WireGuard allow added by hand.
    node.state["ufw"] = {
        "active": True,
        "rules": [
            [LAN.format(lan=lan), ""],
            ["limit 22/tcp", ""],
            [metrics.format(lan), "optimize_pi: node_exporter"],
            ["allow 51820/udp", ""],
            ["allow 51822/udp", ""],
        ],
        "fail": [],
    }

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert [tuple(r) for r in node.state["ufw"]["rules"]] == [
        (LAN.format(lan=lan), "homelab:keep:lan-ssh"),
        ("limit 22/tcp", "homelab:keep:ssh-limit"),
        ("allow 51822/udp", "homelab:wireguard"),
        (metrics.format(hosts["daniel-box"]["server_ip"]), "homelab:node-exporter"),
        (
            metrics.format(hosts["daniel-box"]["k3s_node_wifi_standby_address"]),
            "homelab:node-exporter-wifi",
        ),
        (
            metrics.format(hosts["daniel-server"]["server_ip"]),
            "homelab:node-exporter-drill",
        ),
    ]
    assert not [c for c in node.calls("ufw") if c["argv"][1:2] == ["--force"]]
    # A job's service is neither enabled nor active, so installing it never runs it: the reboot
    # waits for its timer.
    calls = [c["argv"] for c in node.calls("systemctl")]
    for job in ("homelab-reboot", "homelab-aide-check"):
        assert not [c for c in calls if f"{job}.service" in c and "start" in c[1]], job

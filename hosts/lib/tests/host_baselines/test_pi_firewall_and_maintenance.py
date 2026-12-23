"""The Pi's last three `initial_setup` subjects as packaged components.

`fail2ban`, `integrity-scans`, `postfix`, `accounting`, `host-maintenance` and `ssh-firewall`, with
the Pi package's own ufw rules, replace initial_setup's fail2ban group, maintenance crons and ufw
tasks on daniel-pi. These tests hold what the move must keep: rkhunter runs without AIDE and
downloads nothing, the weekly reboot refuses after a failed validation, and reconcile adopts the
Pi's Ansible-era firewall rules in place. `test_shared_host_baseline.py` holds the timers, the
scans' credentials and the reboot's ping on every host.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_firewall_and_maintenance.py
"""

import os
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
    return host_mode.render_host("daniel-pi")


@pytest.fixture(scope="module")
def context() -> dict:
    return render_context(None, "daniel-pi", inventory=REPO_INVENTORY)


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


def test_the_jail_postfix_and_sysstat_edits_restart_their_daemon(package):
    assert package.activations["/etc/fail2ban/jail.d/homelab.conf"] == (
        "try-restart:fail2ban.service"
    )
    assert "banaction = ufw" in _text(package, "/etc/fail2ban/jail.d/homelab.conf")
    assert package.activations["/etc/postfix/main.cf"] == "try-restart:postfix.service"
    assert package.activations["/etc/default/sysstat"] == "try-restart:sysstat.service"
    postfix = {e["line"] for e in package.lines if e["path"] == "/etc/postfix/main.cf"}
    assert "inet_interfaces = loopback-only" in postfix


def _reboot(package, tmp_path: Path, *, validate_failed: bool):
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
    )
    script = _text(package, "/usr/lib/homelab/homelab-reboot").replace(
        "/sbin/shutdown", "shutdown"
    )
    result = run(
        [str(write_exec(tmp_path / "homelab-reboot", script))],
        env={
            **os.environ,
            "HOMELAB_ROOT": str(root),
            "CREDENTIALS_DIRECTORY": str(creds),
        },
        stub_bin=stubs,
    )
    return result, calls.read_text().splitlines() if calls.exists() else []


def test_the_weekly_reboot_refuses_while_reconcile_validation_failed(package, tmp_path):
    result, calls = _reboot(package, tmp_path, validate_failed=True)

    assert result.returncode == 1
    assert calls == []


def test_reconcile_adopts_the_pis_ansible_era_rules_and_deletes_only_the_stale_allow(
    package, tmp_path, context
):
    node = seeded_pi(package, tmp_path)
    lan = context["lan_subnet"]
    metrics = f"allow from {lan} to any port {{}} proto tcp"
    # The Pi's rules as the Ansible tasks wrote them, plus the WireGuard allow added by hand.
    node.state["ufw"] = {
        "active": True,
        "rules": [
            [LAN.format(lan=lan), ""],
            ["limit 22/tcp", ""],
            [metrics.format(9100), "optimize_pi: node_exporter"],
            [metrics.format(9323), "docker_install: dockerd metrics"],
            [metrics.format(1338), "docker_install: containerd metrics"],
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
        (metrics.format(9100), "homelab:node-exporter"),
        (metrics.format(9323), "homelab:dockerd-metrics"),
        (metrics.format(1338), "homelab:containerd-metrics"),
        ("allow 51822/udp", "homelab:wireguard"),
    ]
    assert not [c for c in node.calls("ufw") if c["argv"][1:2] == ["--force"]]
    # A job's service is neither enabled nor active, so installing it never runs it: the reboot
    # waits for its timer.
    calls = [c["argv"] for c in node.calls("systemctl")]
    for job in ("homelab-reboot", "homelab-aide-check", "homelab-docker-prune"):
        assert not [c for c in calls if f"{job}.service" in c and "start" in c[1]], job
    # The jail file changed, so fail2ban restarts, and only after its config test.
    calls = [c["argv"] for c in node.calls()]
    test = calls.index(["fail2ban-client", "-t"])
    assert ["systemctl", "try-restart", "fail2ban.service"] in calls[test:]

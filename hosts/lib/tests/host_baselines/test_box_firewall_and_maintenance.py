"""daniel-box ships the same last three `initial_setup` subjects as the Pi and daniel-server.

The components are host-neutral and `test_pi_firewall_and_maintenance.py` holds their content;
`test_shared_host_baseline.py` holds the timers, the scans and the reboot on every host. These
tests hold what is specific to this host: the firmware update runs the maintenance wrapper, and
reconcile adopts the two SSH rules and the k3s rules, and leaves the rules it already labels alone.

Run: uv run pytest hosts/lib/tests/host_baselines/test_box_firewall_and_maintenance.py
"""

import json

import pytest
from _reconcile_arms import live_unit
from test_pi_sshd_apt_and_tuning import seeded_pi
from test_pi_firewall_and_maintenance import LAN, _text

from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode

HOST = "daniel-box"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host(HOST)


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files["/usr/lib/homelab/manifest.json"][0])


@pytest.fixture(scope="module")
def context() -> dict:
    return render_context(None, HOST, inventory=REPO_INVENTORY)


def test_the_firmware_update_runs_the_maintenance_wrapper(package):
    unit = _text(package, "/usr/lib/systemd/system/homelab-firmware-update.service")
    assert "ExecStart=/usr/lib/homelab/host-maintenance firmware-update\n" in unit
    assert "SyslogIdentifier=fwupd-auto\n" in unit


def test_reconcile_adopts_the_ssh_rules_and_leaves_the_rules_it_already_holds(
    package, manifest, tmp_path, context
):
    node = seeded_pi(package, tmp_path)
    node.state["host"] = HOST
    node.state["installed"][f"homelab-{HOST}"] = node.state["installed"].pop(
        "homelab-daniel-pi"
    )
    node.state["users"] = {u["name"]: u["uid"] for u in manifest["users"]["users"]}
    node.state["gids"] = {u["name"]: u["gid"] for u in manifest["users"]["users"]}
    # The package's filter restarts rsyslog, which the Pi fixture masks.
    live_unit(node, "rsyslog.service")
    # t2-egress restarts squid, a dependency the Pi fixture never installed.
    live_unit(node, "squid.service")
    lan = context["lan_subnet"]
    k3s = [
        r
        for r in manifest["ufw"]["rules"]
        if r["id"].startswith(("k3s-join-", "coredns-host-"))
    ]
    builder = [
        [r["spec"], f"homelab:{r['id']}"]
        for r in manifest["ufw"]["rules"]
        if r["id"].startswith(("apt-repo-", "deploy-ui-", "tft-dev-"))
    ]
    others = builder
    node.state["ufw"] = {
        "active": True,
        "rules": [[LAN.format(lan=lan), ""], ["limit 22/tcp", ""]]
        + [[r["spec"], ""] for r in k3s]
        + others,
        "policy": {"incoming": "deny", "outgoing": "allow", "routed": "deny"},
        "fail": [],
    }

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert [tuple(r) for r in node.state["ufw"]["rules"]] == [
        (LAN.format(lan=lan), "homelab:keep:lan-ssh"),
        ("limit 22/tcp", "homelab:keep:ssh-limit"),
    ] + [
        (
            r["spec"],
            f"homelab:keep:{r['id']}" if r.get("keep") else f"homelab:{r['id']}",
        )
        for r in k3s
    ] + [tuple(r) for r in others]
    # A `ufw default` or enable on an active k3s node reloads the ruleset under kube-router, wiping
    # the before chains.
    ufw = [c["argv"][1:] for c in node.calls("ufw")]
    assert not [a for a in ufw if a[:1] in (["--force"], ["default"], ["delete"])]

"""qbittorrent's wireguard sidecar resets the pod netns before its own init, on every start.

The pod's network namespace outlives the sidecar container, so a container restart inherits the
dead wg0, wg-quick's policy rules, the LAN routes and the kill-switch REJECT from the previous
one, and the Mullvad mod cannot bring a tunnel up behind them. That deadlock survives every
container restart and clears only on a pod delete. `files/netns-reset.sh` makes a container
restart equivalent to that delete. These tests hold the wiring that runs it, then run it against
stub `iptables-restore` and `ip`: it gates before it tears down, and it fails closed.
"""

import os
from ipaddress import IPv4Network, collapse_addresses
from pathlib import Path

import pytest

from _helpers import K8S_ROLES
from _k8s_render import rendered_role_docs
from lib.proc_testing import fake_bin, run
from lib.render_context import render_context

SCRIPT = K8S_ROLES / "qbittorrent/files/netns-reset.sh"


def _sidecar(role="qbittorrent"):
    for _role, _tpl, doc in rendered_role_docs(role):
        if doc["kind"] == "Deployment":
            spec = doc["spec"]["template"]["spec"]
            return spec, next(
                c for c in spec["initContainers"] if c["name"] == "wireguard"
            )
    raise AssertionError(f"{role} Deployment did not render")


@pytest.mark.parametrize("role", ["qbittorrent", "slskd"])
def test_only_the_cluster_range_stays_off_the_tunnel(role):
    """One range, so the kubelet, Traefik and the in-cluster callers keep their return path."""
    cluster = render_context(K8S_ROLES / role)
    cidrs = [IPv4Network(str(cluster[k])) for k in ("k3s_pod_cidr", "k3s_service_cidr")]
    _spec, wg = _sidecar(role)
    env = {e["name"]: e.get("value") for e in wg["env"]}
    kept = [IPv4Network(n) for n in env["LAN_NETWORKS"].split(",")]
    assert kept == list(collapse_addresses(cidrs))


def test_the_sidecar_runs_the_reset_before_init_and_keeps_init_as_pid_1():
    # fact: k8s/roles/qbittorrent/CLAUDE.md#A VPN kill-switch outlives the container it fenced
    _spec, wg = _sidecar()
    command = " ".join(wg["command"])
    assert "netns-reset.sh && exec /init" in command, (
        f"the reset must run first and hand PID 1 to /init with exec, got {command!r}"
    )


def test_the_reset_script_is_mounted_from_the_configmap_that_carries_it():
    spec, wg = _sidecar()
    mount = next(m for m in wg["volumeMounts"] if m["name"] == "netns-reset")
    assert wg["command"][-1].startswith(mount["mountPath"] + "/"), (
        "the command path must sit under the ConfigMap mount"
    )
    volume = next(v for v in spec["volumes"] if v["name"] == "netns-reset")
    assert volume["configMap"]["defaultMode"] == 0o555, "the script must be executable"
    configmaps = {
        doc["metadata"]["name"]: doc
        for _role, _t, doc in rendered_role_docs("qbittorrent")
        if doc["kind"] == "ConfigMap"
    }
    carried = configmaps[volume["configMap"]["name"]]["data"]["netns-reset.sh"]
    assert carried.strip() == SCRIPT.read_text().strip(), (
        "the ConfigMap must carry files/netns-reset.sh verbatim"
    )


def test_the_gate_scopes_to_the_uid_qbittorrent_actually_runs_as():
    # The script reads PUID from the sidecar's environment and qbittorrent runs as its own
    # container's runAsUser;
    # if the two decouple, the gate matches nothing and reads green.
    spec, wg = _sidecar()
    qbt = next(c for c in spec["containers"] if c["name"] == "qbittorrent")
    env = {e["name"]: e.get("value") for e in wg["env"]}
    assert env["PUID"] == str(qbt["securityContext"]["runAsUser"]), (
        "the sidecar's PUID must be the uid qbittorrent runs as"
    )


@pytest.mark.parametrize("role", ["qbittorrent", "slskd"])
def test_the_pod_presets_the_sysctl_wg_quick_aborts_without(role):
    """The sysctl shares the pod's securityContext, where a second writer replaces it."""
    spec, _wg = _sidecar(role)
    assert {
        "name": "net.ipv4.conf.all.src_valid_mark",
        "value": "1",
    } in spec["securityContext"]["sysctls"]


STUB_IP = """#!/bin/sh
echo "ip $*" >> "$STUB_DIR/calls"
case "$*" in
  "-4 route show default") cat "$STUB_DIR/main_default" ;;
  "-4 route show table 51819 default") cat "$STUB_DIR/stashed_default" ;;
esac
"""
STUB_RESTORE = """#!/bin/sh
echo gate >> "$STUB_DIR/calls"
cat > "$STUB_DIR/rules"
exit "$RESTORE_RC"
"""
ROUTE = "default via 10.42.1.1 dev eth0"


def _run_reset(
    tmp_path: Path, main: str = "", stashed: str = "", restore_rc: int = 0
) -> tuple[int, list[str], str]:
    """The script's exit code, its `iptables-restore` and `ip` calls in order, and its output."""
    stubs = fake_bin(tmp_path / "bin", ip=STUB_IP, **{"iptables-restore": STUB_RESTORE})
    (tmp_path / "main_default").write_text(main)
    (tmp_path / "stashed_default").write_text(stashed)
    env = {
        **os.environ,
        "STUB_DIR": str(tmp_path),
        "RESTORE_RC": str(restore_rc),
        "LAN_NETWORKS": "10.42.0.0/15",
        "PUID": "1000",
    }
    done = run(["sh", str(SCRIPT)], env=env, stub_bin=stubs)
    return done.returncode, (tmp_path / "calls").read_text().splitlines(), done.stdout


def test_the_gate_goes_up_before_the_stale_tunnel_comes_down(tmp_path):
    # Without the fwmark exemption the gate rejects WireGuard's encrypted carrier on eth0, which
    # still belongs to qbittorrent's socket.
    rc, calls, _out = _run_reset(tmp_path, stashed=ROUTE)
    assert rc == 0
    assert (
        "-A OUTPUT ! -o wg0 -m mark ! --mark 51820 -m owner --uid-owner 1000 "
        "-m addrtype ! --dst-type LOCAL -j REJECT"
    ) in (tmp_path / "rules").read_text().splitlines()
    assert calls[0] == "gate", calls
    assert {"ip link del wg0", f"ip -4 route add {ROUTE}"} <= set(calls), calls


def test_a_gate_that_cannot_be_installed_leaves_the_netns_untouched(tmp_path):
    rc, calls, _out = _run_reset(tmp_path, stashed=ROUTE, restore_rc=1)
    assert (rc, calls) == (1, ["gate"])


def test_a_start_with_a_default_route_stashes_it_in_the_netns(tmp_path):
    _rc, calls, _out = _run_reset(tmp_path, main=ROUTE)
    assert f"ip -4 route replace {ROUTE} table 51819" in calls, calls


def test_a_start_after_a_failed_tunnel_restores_the_default_route(tmp_path):
    # LSIO's svc-wireguard deletes the default route when a tunnel fails to come up; the route
    # belongs to the pod netns, and without it no later start reaches CoreDNS or Mullvad.
    _rc, calls, out = _run_reset(tmp_path, stashed=ROUTE)
    assert f"ip -4 route add {ROUTE}" in calls, calls
    assert "restoring default via 10.42.1.1" in out

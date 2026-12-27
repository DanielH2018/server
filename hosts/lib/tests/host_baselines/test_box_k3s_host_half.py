"""daniel-box's package holds the k3s server's host half.

The state moved from `setup/k3s`. These tests hold what the move must keep: each cron
is replaced by a timer on the same schedule, the file an installed unit reads exists at
the path it names, the live ufw rules are adopted rather than added, and a change to a netplan
file never reconfigures the link an SSH session rides on.

Run: uv run pytest hosts/lib/tests/host_baselines/test_box_k3s_host_half.py
"""

import json

import pytest
from _readonly_kubeconfig import TOKEN, run_kubeconfig, written_kubeconfig
from _readonly_kubeconfig import UNIT as KUBECONFIG_UNIT
from _wifi_fallback import WIFI_FILE

from lib import yaml_fast
from lib.estate import REPO_INVENTORY, Estate, role_defaults
from lib.json_types import as_object
from lib.render_context import render_context
from lib.repo_paths import K3S_DEFAULTS, REPO
from renderer.renderer_lib import host as host_mode

HOST = "daniel-box"
SYSTEM = "/usr/lib/systemd/system/"
TOOLS = REPO / "hosts" / "packages" / "homelab-tools" / "package.yml"
ADMIN_KUBECONFIG = "/etc/rancher/k3s/k3s.yaml"
FLOW_CONTROL = ("AutoNegotiationFlowControl", "RxFlowControl", "TxFlowControl")
# Each cron file `setup/k3s` installed, with the timer that replaces it and its OnCalendar.
TIMERS = {
    "longhorn-backup-health": ("homelab-longhorn-backup-health", "*:00/10"),
    "disk-health": ("homelab-disk-health", "*:00/10"),
    "etcd-token-drift": ("homelab-etcd-token-drift", "*-*-* 2:45:00"),
    "b2-retention": ("homelab-b2-retention", "*-*-* 7:30:00"),
    "etcd-restore-drill": ("homelab-etcd-restore-drill", "Mon *-*-* 10:20:00"),
}


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host(HOST)


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files["/usr/lib/homelab/manifest.json"][0])


def text(package, path: str) -> str:
    body = package.files[path][0]
    return body.decode() if isinstance(body, bytes) else body


@pytest.mark.parametrize("cron", sorted(TIMERS))
def test_each_timer_keeps_its_crons_schedule(package, manifest, cron):
    unit, calendar = TIMERS[cron]
    assert f"{unit}.timer" in manifest["enable_links"]
    assert f"OnCalendar={calendar}\n" in text(package, f"{SYSTEM}{unit}.timer")
    assert "ExecStart=" in text(package, f"{SYSTEM}{unit}.service")


def test_the_b2_timer_touches_the_stamp_check_10_reads(package):
    service = text(package, f"{SYSTEM}homelab-b2-retention.service")
    shim = text(package, "/usr/lib/homelab/longhorn-backup-health.sh")
    stamp = "/var/lib/longhorn-cron-fired/b2-retention"
    assert f"ExecStartPre=-/usr/bin/touch {stamp}\n" in service
    assert f'LONGHORN_B2_RETENTION_CRON_FIRED_STAMP="{stamp}"' in shim
    timer = f"{SYSTEM}homelab-b2-retention.timer"
    assert f'LONGHORN_B2_RETENTION_CRON_FILE="{timer}"' in shim
    assert timer in package.files


def test_the_restore_credentials_are_a_root_only_output_at_the_runbooks_path(package):
    (output,) = [o for o in package.outputs if "r2_bucket" in o["keys"]]
    assert output["destination"] == "etc/rancher/k3s/etcd-s3.env"
    assert (output["mode"], output["owner"]) == ("0600", "root")
    assert sorted(output["keys"]) == [
        "r2_access_key_id",
        "r2_account_id",
        "r2_bucket",
        "r2_secret_access_key",
    ]
    assert "/etc/rancher/k3s/etcd-s3.env" in package.links


def test_longhorns_prerequisites_multipath_drop_in_and_the_inotify_limit_ship(package):
    assert {"open-iscsi", "nfs-common", "multipath-tools"} <= set(package.depends)
    drop_in = "/etc/multipath/conf.d/50-homelab-longhorn.conf"
    assert 'devnode "^sd[a-z0-9]+"' in text(package, drop_in)
    assert package.activations[drop_in] == "reload:multipathd.service"
    inotify = "/etc/sysctl.d/90-homelab-k3s-node.conf"
    assert package.files[inotify][0] == b"fs.inotify.max_user_instances=1024\n"
    assert package.activations[inotify] == "sysctl"


def test_the_join_rules_equal_the_role_ports_and_are_kept(manifest):
    server, pi5 = render_context(None, HOST, inventory=REPO_INVENTORY)[
        "k3s_agent_node_ips"
    ]
    expected = {
        f"allow from {server} to any port {p['port']} proto {p['proto']}"
        for p in role_defaults(K3S_DEFAULTS.parents[1])["k3s_join_server_ports"]
    } | {
        f"allow from {pi5} to any port 6443 proto tcp",
        f"allow from {pi5} to any port 8472 proto udp",
    }
    rules = [r for r in manifest["ufw"]["rules"] if r["id"].startswith("k3s-join-")]
    assert {r["spec"] for r in rules} == expected
    assert all(r["keep"] for r in rules)


def test_the_forwarder_runs_the_pinned_binary(package, manifest):
    unit = text(package, f"{SYSTEM}coredns-host.service")
    assert (
        "ExecStart=/usr/lib/homelab/bin/coredns -conf /etc/coredns/Corefile\n" in unit
    )
    assert "coredns-host.service" in manifest["enable_links"]
    tools: dict = as_object(yaml_fast.safe_load(TOOLS.read_text()), "package.yml")
    pins = tools["tools"]["coredns"]
    assert pins["amd64"]["version"] == pins["arm64"]["version"]
    assert pins["amd64"]["member"] == "coredns"


def test_the_resolver_names_only_the_forwarder(package):
    lines = text(package, "/etc/resolv.conf").splitlines()
    assert [line for line in lines if line.startswith("nameserver")] == [
        "nameserver 127.0.0.1"
    ]


@pytest.mark.parametrize(
    "path",
    ["/etc/netplan/90-homelab-static-address.yaml", "/etc/netplan/99-homelab-dns.yaml"],
)
def test_a_netplan_file_goes_live_at_the_next_boot(package, path):
    assert package.activations[path] == "manual:systemd-networkd.service"
    assert package.files[path][1] == 0o600


def test_eno1_turns_flow_control_off_and_keeps_its_onboard_name_from_the_next_boot(
    package,
):
    path = "/usr/lib/systemd/network/50-homelab-eno1.link"
    keys = text(package, path).splitlines()
    link = dict(
        line.split("=", 1) for line in keys if "=" in line and not line.startswith("#")
    )
    assert package.activations[path] == "reboot"
    assert link["Path"] == "pci-0000:02:00.0"
    assert {key: link[key] for key in FLOW_CONTROL} == dict.fromkeys(FLOW_CONTROL, "no")
    assert "onboard" in link["NamePolicy"].split()
    assert Estate().own_vars(HOST)["k3s_node_static_link"] == "eno1"


def test_the_kubeconfig_oneshot_writes_the_token_and_the_admin_ca(package, tmp_path):
    result = run_kubeconfig(
        package,
        tmp_path,
        ADMIN_KUBECONFIG,
        "clusters:\n- cluster:\n    certificate-authority-data: Q0E=\n",
    )
    assert result.returncode == 0, result.stderr
    dest, config = written_kubeconfig(tmp_path)
    assert config["users"][0]["user"]["token"] == TOKEN
    assert config["clusters"][0]["cluster"] == {
        "server": "https://127.0.0.1:6443",
        "certificate-authority-data": "Q0E=",
    }
    assert oct(dest.stat().st_mode & 0o777) == "0o600"


def test_the_kubeconfig_oneshot_refuses_an_admin_file_with_no_ca(package, tmp_path):
    result = run_kubeconfig(package, tmp_path, ADMIN_KUBECONFIG, "clusters: []\n")
    assert result.returncode == 1
    assert "no certificate-authority-data" in result.stderr
    assert not list(tmp_path.glob("home/*/.kube/config"))


def test_the_kubeconfig_oneshot_waits_for_k3s_and_restarts_on_a_rotated_token(package):
    (output,) = [o for o in package.outputs if o["keys"] == ["k3s_readonly_token"]]
    assert output["dependents"] == ["homelab-k3s-kubeconfig.service"]
    unit = text(package, KUBECONFIG_UNIT)
    assert (
        f"LoadCredential=k3s_readonly_token:/run/homelab-secrets/{output['destination']}\n"
        in unit
    )
    # A rebuild installs the package before k3s starts, and a failed unit would hold the host.
    assert f"ConditionPathExists={ADMIN_KUBECONFIG}\n" in unit


def test_the_wifi_secrets_reach_netplan_only_through_the_guarded_copy(package):
    """A symlink in /etc/netplan would fail `netplan generate` while the output is missing."""
    assert WIFI_FILE not in package.links and WIFI_FILE not in package.files
    (output,) = [o for o in package.outputs if "wifi_password" in o["keys"]]
    assert output["persist"] is True
    assert output["dependents"] == ["homelab-netplan-wifi.service"]

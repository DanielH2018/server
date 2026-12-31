"""The host-pod-egress component: its ruleset, its units, its recorder and its check.

nft itself checks the syntax on the host, in the loader's ExecStartPre=, because a check here
would need CAP_NET_ADMIN.

Run: uv run pytest hosts/lib/tests/components/test_host_pod_egress_component.py
"""

import json
import pwd
import re
import sys

from _host_packages import installed_check_list
import _host_packages
import pytest
import yaml

from lib import yaml_fast
from lib.estate import Inventory, shared_vars
from lib.inventory_lists import host_vars_file
from lib.json_types import as_object, as_object_list
from lib.proc_testing import run, write_exec
from lib.render_guard import copy_host_files
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode
from _setup_render import CLAUDE_CODE, role_context

NODES = ("daniel-box", "daniel-server")
RULESET = "/usr/lib/homelab/host-pod-egress.nft"
LOADER = "/usr/lib/systemd/system/homelab-host-pod-egress.service"
CHECK = "/usr/lib/homelab/host-pod-egress-check"
RECORDER = REPO / "hosts/components/host-pod-egress/files/host_pod_egress.py"
CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
COMPONENT = REPO / "hosts/components/host-pod-egress/component.yml"
OWN_TABLE = "inet host_pod_egress"
OBSERVABILITY = REPO / "k8s/roles/observability/templates/config"
TRAEFIK_DEFAULTS = REPO / "k8s/roles/traefik/defaults/main.yml"


@pytest.fixture(scope="module")
def packages() -> dict[str, host_mode.Package]:
    return {node: _host_packages.package(node) for node in NODES}


@pytest.fixture(scope="module")
def box_off(tmp_path_factory) -> host_mode.Package:
    """daniel-box with the component switched off."""
    host_vars = copy_host_files(tmp_path_factory.mktemp("off") / "hosts")
    path = host_vars_file("daniel-box", host_vars)
    values = yaml.safe_load(path.read_text())
    values["host_pod_egress_enabled"] = False
    path.write_text(yaml.safe_dump(values))
    return host_mode.render_host("daniel-box", inventory=Inventory(host_vars=host_vars))


def rendered(package: host_mode.Package, path: str) -> str:
    return package.files[path][0].decode()


def statements(text: str) -> list[str]:
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def foreign_tables(text: str) -> list[str]:
    """Each statement that names a table other than `inet host_pod_egress`, or names none."""
    found = []
    for statement in statements(text):
        match = re.match(
            r"(?:add|flush|delete) (?:table|chain|set|rule) (\S+ \S+)", statement
        )
        if not match or match.group(1) != OWN_TABLE:
            found.append(statement)
    return found


def rules(package: host_mode.Package) -> list[str]:
    return [
        s for s in statements(rendered(package, RULESET)) if s.startswith("add rule")
    ]


def test_the_ruleset_names_only_its_own_table_is_clean(packages, box_off):
    for package in (*packages.values(), box_off):
        assert statements(rendered(package, RULESET))
        assert foreign_tables(rendered(package, RULESET)) == []


def test_a_statement_on_another_table_is_flagged(packages):
    planted = rendered(packages["daniel-box"], RULESET) + "\nflush ruleset\n"
    assert foreign_tables(planted) == ["flush ruleset"]


def test_the_switched_off_ruleset_deletes_the_table_and_the_check_stops_reading_it(
    packages, box_off
):
    assert statements(rendered(box_off, RULESET)) == [
        f"add table {OWN_TABLE}",
        f"delete table {OWN_TABLE}",
    ]
    assert f"delete table {OWN_TABLE}" not in statements(
        rendered(packages["daniel-box"], RULESET)
    )
    reads = 'host-pod-egress-record" || SUCCESS=0'
    assert reads in rendered(packages["daniel-box"], CHECK)
    assert reads not in rendered(box_off, CHECK)


@pytest.mark.parametrize("node", NODES)
def test_each_connection_to_a_cluster_address_is_recorded_as_dialled(packages, node):
    record, refuse = rules(packages[node])
    shared = shared_vars()
    ranges = f"{{ {shared['k3s_pod_cidr']}, {shared['k3s_service_cidr']} }}"
    assert record.startswith(
        f"add rule {OWN_TABLE} output meta skuid != 0 ct state new "
    )
    key = "meta skuid . ct original ip daddr . meta l4proto . ct original proto-dst"
    assert f"ct original ip daddr {ranges} update @seen {{ {key} }} " in record
    assert not re.search(r"\b(accept|drop|reject)\b", record), "a verdict here"
    assert "reject" in refuse


def refused(rule: str, user: str, address: str, port: int) -> bool:
    """Whether the rendered refusal matches a new TCP connection, after DNAT, by `user`."""
    match = re.fullmatch(
        rf'add rule {OWN_TABLE} output meta skuid "(\S+)" ct state new '
        r"ip daddr (\S+)\.0\.0/16 tcp dport \{ ([\d, ]+) \} counter reject with tcp reset "
        r'comment "host-pod-egress refuse"',
        rule,
    )
    assert match, rule
    name, prefix, ports = match.groups()
    return (
        user == name
        and address.startswith(f"{prefix}.")
        and str(port) in ports.split(", ")
    )


@pytest.mark.parametrize("node", NODES)
def test_only_the_agent_user_is_refused_and_only_the_telemetry_ports(packages, node):
    rule = rules(packages[node])[1]
    pod = shared_vars()["k3s_pod_cidr"].replace("0.0/16", "1.20")
    telemetry = [
        int(port)
        for store in ("loki", "tempo")
        for port in re.findall(
            r"^\s*http_listen_port: (\d+)$",
            (OBSERVABILITY / f"{store}.yaml.j2").read_text(),
            re.M,
        )
    ]
    assert len(telemetry) == 2
    for port in telemetry:
        assert refused(rule, "claude", pod, port)
        assert not refused(rule, "ubuntu", pod, port)
    # The collector, Prometheus, and the port Traefik serves loki-homelab's route on.
    traefik = as_object(yaml_fast.safe_load(TRAEFIK_DEFAULTS.read_text()), "traefik")
    for port in (4317, 9090, int(str(traefik["traefik_k8s_https_port"]))):
        assert not refused(rule, "claude", pod, port)


def declared_users(node: str) -> set[str]:
    spec = REPO / "hosts" / node / "package.yml"
    doc = as_object(yaml_fast.safe_load(spec.read_text()), node)
    return {str(user["name"]) for user in as_object_list(doc["users"], f"{node} users")}


def unknown_users(rule_lines: list[str], declared: set[str]) -> set[str]:
    """Each user name a rule matches that the host does not declare."""
    named = set(re.findall(r'meta skuid "([^"]+)"', "\n".join(rule_lines)))
    return named - declared


@pytest.mark.parametrize("node", NODES)
def test_every_user_the_ruleset_names_exists_on_its_host_is_clean(packages, node):
    assert 'meta skuid "claude"' in rules(packages[node])[1]
    assert unknown_users(rules(packages[node]), declared_users(node)) == set()
    agent = role_context(CLAUDE_CODE)["claude_code_agent_user"]
    component = as_object(yaml_fast.safe_load(COMPONENT.read_text()), "component")
    defaults = as_object(component["defaults"], "defaults")
    assert defaults["host_pod_egress_agent_user"] == agent


def test_a_user_the_host_does_not_have_is_flagged():
    planted = ['add rule inet t output meta skuid "claude-triage" counter']
    assert unknown_users(planted, declared_users("daniel-server")) == {"claude-triage"}


@pytest.mark.parametrize("node", NODES)
def test_the_loader_delays_no_other_unit_and_logs_the_record_when_it_stops(
    packages, node
):
    unit = rendered(packages[node], LOADER)
    assert not re.findall(r"^(?:Before|RequiredBy)=.*$", unit, re.M)
    assert "ExecStop=-/usr/lib/homelab/host-pod-egress-record\n" in unit
    assert "After=rsyslog.service\n" in unit


def element(uid, address: str, protocol, port: int) -> dict:
    return {"elem": {"val": {"concat": [uid, address, protocol, port]}, "expires": 9}}


def listing(*elements, comments=("record", "refuse")) -> str:
    """What `nft -j list table` prints for the loaded table."""
    return json.dumps(
        {
            "nftables": [
                {"set": {"name": "seen", "elem": list(elements)}},
                *[{"rule": {"comment": f"host-pod-egress {c}"}} for c in comments],
            ]
        }
    )


def recorded(tmp_path, output: str, status: int = 0):
    """The recorder run against a stub nft that prints `output`."""
    (tmp_path / "listing").write_text(output)
    nft = write_exec(
        tmp_path / "nft", f"#!/bin/sh\ncat {tmp_path / 'listing'}\nexit {status}\n"
    )
    script = tmp_path / "record.py"
    script.write_text(RECORDER.read_text().replace('"/usr/sbin/nft"', f'"{nft}"'))
    assert str(nft) in script.read_text()
    (tmp_path / "state").mkdir(exist_ok=True)
    return run(
        [sys.executable, str(script)],
        env={"STATE_DIRECTORY": str(tmp_path / "state")},
    )


def test_each_entry_is_logged_once_with_the_users_name(tmp_path):
    zero = pwd.getpwuid(0).pw_name
    first = element(0, "10.43.0.1", "tcp", 443)
    done = recorded(tmp_path, listing(first))
    assert done.returncode == 0, done.stderr
    assert done.stderr == f"reached user={zero} addr=10.43.0.1 proto=tcp port=443\n"

    second = element("claude", "10.42.1.9", 17, 53)
    done = recorded(tmp_path, listing(first, second))
    assert done.stderr == "reached user=claude addr=10.42.1.9 proto=udp port=53\n"


@pytest.mark.parametrize(
    ("output", "status"),
    [
        pytest.param("", 1, id="no-table"),
        pytest.param(listing(comments=("record",)), 0, id="no-refusal"),
        pytest.param(listing(comments=("refuse",)), 0, id="no-record"),
    ],
)
def test_a_missing_table_or_rule_is_flagged(tmp_path, output, status):
    assert recorded(tmp_path, output, status).returncode == 1


@pytest.mark.parametrize(
    ("record_status", "success"),
    [pytest.param(0, 1, id="whole"), pytest.param(1, 0, id="missing")],
)
def test_the_check_writes_what_the_recorder_reports(
    packages, tmp_path, record_status, success
):
    (tmp_path / "homelab-check-lib.sh").write_bytes(CHECK_LIB.read_bytes())
    write_exec(
        tmp_path / "host-pod-egress-record", f"#!/bin/sh\nexit {record_status}\n"
    )
    script = write_exec(
        tmp_path / "host-pod-egress-check", rendered(packages["daniel-box"], CHECK)
    )
    done = run(
        [str(script)],
        env={
            "PATH": "/usr/bin:/bin",
            "HOMELAB_LIB_DIR": str(tmp_path),
            "TEXTFILE_DIR": str(tmp_path),
            "CHECK_LIST": installed_check_list(tmp_path),
            "HOMELAB_RECHECK_S": "0",
        },
    )
    assert done.returncode == 0, done.stderr
    written = (tmp_path / "host-pod-egress.prom").read_text()
    assert f'homelab_check_success{{check="host-pod-egress"}} {success}\n' in written

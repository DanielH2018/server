"""A node with a static wired link reports whether the gateway answers over that link.

The wired default route outranks the WiFi one while the link keeps carrier, so a NIC whose
transmit queue hangs blackholes the node with no change WiredLinkDown can read.
`wired-gateway-check.sh` in the k3s-server component pings the gateway bound to the link, and
two properties hold:

THE VERDICT IS A REPLY. A ping that gets a reply writes success 1; one that does not writes 0,
and the unit still exits 0 because the verdict is the report.

EXACTLY THE HOSTS whose host_vars set k3s_node_static_link ARM THE TIMER, at a period that fits
three runs inside the deadline, and its unit pings that host's own link.

`test_rule_deadline_literals.py` holds the rules to one Unreachable and NotReporting pair per
host that ships the timer, at the script's DEADLINE_S.

Run: uv run pytest hosts/tests/host_checks/test_wired_gateway_check.py
"""

import os
import re

from _helpers import REPO
from _host_packages import HOSTS, package, shipped_text
from lib.estate import Estate, host_vars
from lib.repo_paths import K3S_SERVER
from lib.proc_testing import fake_bin, run, write_exec

SCRIPT = K3S_SERVER / "files" / "wired-gateway-check.sh"
CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
TIMER = "/usr/lib/systemd/system/homelab-wired-gateway.timer"
SERVICE = "/usr/lib/systemd/system/homelab-wired-gateway.service"


def _run(tmp_path, ping_rc: int) -> tuple[int, dict[str, str], str]:
    """Run the check with `ping` exiting `ping_rc`.

    Returns the exit code, every `homelab_*` series of the check by name, and the argv ping got.
    """
    script = write_exec(tmp_path / "check.sh", SCRIPT.read_text())
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    argv = tmp_path / "ping-argv"
    stubs = fake_bin(
        tmp_path / "bin",
        ping=f'echo "$*" > "{argv}"\nexit {ping_rc}\n',
        ip='echo "10.0.0.1 INCOMPLETE"\n',
    )
    result = run(
        [str(script)],
        env={
            **os.environ,
            "HOMELAB_LIB_DIR": str(CHECK_LIB.parent),
            "TEXTFILE_DIR": str(textfile),
            "WIRED_LINK": "eno1",
            "WIRED_GATEWAY": "10.0.0.1",
        },
        stub_bin=stubs,
    )
    prom = (textfile / "wired-gateway.prom").read_text()
    series = dict(
        re.findall(r'^(homelab_\w+)\{check="wired-gateway"\} (\d+)$', prom, re.M)
    )
    return result.returncode, series, argv.read_text()


def deadline() -> int:
    [found] = re.findall(r"^DEADLINE_S=(\d+)$", SCRIPT.read_text(), re.M)
    return int(found)


def test_a_reply_over_the_link_writes_success_1(tmp_path):
    code, series, argv = _run(tmp_path, ping_rc=0)
    assert (code, series["homelab_check_success"]) == (0, "1")
    assert series["homelab_check_deadline_seconds"] == str(deadline())
    assert "-I eno1 10.0.0.1" in argv


def test_no_reply_writes_success_0_and_exits_0(tmp_path):
    code, series, _ = _run(tmp_path, ping_rc=1)
    assert (code, series["homelab_check_success"]) == (0, "0")


def static_links() -> dict[str, str]:
    """host -> k3s_node_static_link, for every host whose host_vars set one."""
    links = {}
    for host in Estate().hosts():
        link = host_vars(host).get("k3s_node_static_link")
        if link:
            links[host] = link
    return links


def test_static_links_names_both_k3s_nodes():
    assert set(static_links()) == {"daniel-box", "daniel-server"}


def test_only_static_link_hosts_arm_the_timer():
    armed = {
        host
        for host in HOSTS
        if any(
            path.endswith("/homelab-wired-gateway.timer")
            for path in package(host).links
        )
    }
    assert armed == set(static_links())


def test_every_armed_timer_runs_three_times_per_deadline_on_its_own_link():
    for host, link in static_links().items():
        [minutes] = re.findall(
            r"^OnCalendar=\*:0/(\d+)$", shipped_text(host, TIMER), re.M
        )
        assert int(minutes) * 60 * 3 == deadline(), host
        assert f"WIRED_LINK={link} " in shipped_text(host, SERVICE), host

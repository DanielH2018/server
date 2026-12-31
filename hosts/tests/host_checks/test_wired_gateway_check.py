"""A node with a static wired link reports whether the gateway answers over that link.

The wired default route outranks the WiFi one while the link keeps carrier, so a NIC whose
transmit queue hangs blackholes the node with no change WiredLinkDown can read.
`wired-gateway-check.sh` in the k3s-server component pings the gateway bound to the link, and
two properties hold:

THE VERDICT IS A REPLY. A ping that gets a reply writes success 1; one that does not writes 0,
and the unit still exits 0 because the verdict is the report.

THE TIMER of each host whose host_vars set k3s_node_static_link fits three runs inside the
deadline, and its unit pings that host's own link.

Run: uv run pytest hosts/tests/host_checks/test_wired_gateway_check.py
"""

import re

from _host_packages import listed_deadline
from _host_check_run import run_host_check
from _host_packages import shipped_text
from _shell_render import rendered_shell_text
from lib.estate import Estate, host_vars

SCRIPT = rendered_shell_text("components", "k3s-server", "wired-gateway-check.sh.j2")
TIMER = "/usr/lib/systemd/system/homelab-wired-gateway.timer"
SERVICE = "/usr/lib/systemd/system/homelab-wired-gateway.service"


def _run(tmp_path, ping_rc: int) -> tuple[int, dict[str, str], str]:
    """Run the check with `ping` exiting `ping_rc`.

    Returns the exit code, the check's series and the argv ping got.
    """
    argv = tmp_path / "ping-argv"
    code, _, series = run_host_check(
        tmp_path,
        SCRIPT,
        "wired-gateway",
        {
            "ping": f'echo "$*" > "{argv}"\nexit {ping_rc}\n',
            "ip": 'echo "10.0.0.1 INCOMPLETE"\n',
        },
        WIRED_LINK="eno1",
        WIRED_GATEWAY="10.0.0.1",
    )
    return code, series, argv.read_text()


def test_a_reply_over_the_link_writes_success_1(tmp_path):
    code, series, argv = _run(tmp_path, ping_rc=0)
    assert (code, series["homelab_check_success"]) == (0, "1")
    assert series["homelab_check_deadline_seconds"] == listed_deadline("wired-gateway")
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


def test_every_armed_timer_runs_three_times_per_deadline_on_its_own_link():
    links = static_links()
    assert links
    for host, link in links.items():
        [minutes] = re.findall(
            r"^OnCalendar=\*:0/(\d+)$", shipped_text(host, TIMER), re.M
        )
        assert int(minutes) * 60 * 3 == int(listed_deadline("wired-gateway")), host
        assert f"WIRED_LINK={link} " in shipped_text(host, SERVICE), host

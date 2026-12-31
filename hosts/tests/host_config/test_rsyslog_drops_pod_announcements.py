"""The rsyslog filter drops ufw's blocks of the pods' announcements and keeps every other kernel line.

The rule's `re_match` pattern is read out of the shipped file. It runs under Python's `re`, which
agrees with POSIX ERE on the subset it uses.
"""

import re

import pytest
from _host_packages import shipped_text

FILTER_DEST = "/etc/rsyslog.d/49-homelab-info-filter.conf"
# Every host ships the same untemplated file; test_journald_syslog_forwarding holds the listing.
HOST = "daniel-server"
SOURCE = "SRC=fe80:0000:0000:0000:28a5:ddff:fe2b:b175"
MULTICAST = "DST=ff02:0000:0000:0000:0000:0000:0000"


@pytest.mark.parametrize(
    ("msg", "dropped"),
    [
        pytest.param(
            f"[UFW BLOCK] IN=cni0 OUT=cni0 PHYSIN=veth1 {SOURCE} {MULTICAST}:0002 LEN=56",
            True,
            id="router-solicitation",
        ),
        pytest.param(
            f"[UFW BLOCK] IN=cni0 OUT=cni0 PHYSIN=veth1 {SOURCE} {MULTICAST}:0016 LEN=76",
            True,
            id="group-report",
        ),
        pytest.param(
            f"[UFW BLOCK] IN=eno1 OUT= {SOURCE} {MULTICAST}:0002 LEN=56",
            False,
            id="same-packet-from-the-lan",
        ),
        pytest.param(
            "[UFW BLOCK] IN=cni0 OUT=cni0 PHYSIN=veth1 SRC=10.42.0.9 DST=10.42.0.17 LEN=60",
            False,
            id="pod-to-pod",
        ),
        # Two alerts read these kernel lines from Loki.
        pytest.param(
            "Out of memory: Killed process 4242 (python3) total-vm:1024kB",
            False,
            id="oom-kill",
        ),
        pytest.param(
            "EXT4-fs (dm-0): Remounting filesystem read-only",
            False,
            id="read-only-remount",
        ),
    ],
)
def test_only_a_blocked_pod_announcement_is_dropped(msg: str, dropped: bool):
    (rule,) = [
        line
        for line in shipped_text(HOST, FILTER_DEST).splitlines()
        if "re_match($msg" in line
    ]
    assert '$syslogfacility-text == "kern"' in rule
    (literal,) = re.findall(r're_match\(\$msg, "((?:[^"\\]|\\.)*)"\)', rule)
    pattern = literal.replace("\\\\", "\\")
    assert (re.search(pattern, msg) is not None) == dropped

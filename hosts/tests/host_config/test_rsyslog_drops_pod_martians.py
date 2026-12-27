"""The rsyslog filter drops the kernel's pod-to-pod martian lines and keeps every other kernel line.

The rule's `re_match` pattern and `contains` literal are read out of the shipped file. The pattern
runs under Python's `re`, which agrees with POSIX ERE on the subset it uses.
"""

import re

import pytest
from _host_packages import shipped_text

FILTER_DEST = "/etc/rsyslog.d/49-homelab-info-filter.conf"
# Every host ships the same untemplated file; test_journald_syslog_forwarding holds the listing.
HOST = "daniel-server"


@pytest.mark.parametrize(
    ("msg", "dropped"),
    [
        pytest.param(
            "IPv4: martian source 10.42.0.17 from 10.42.0.9, on dev eth0",
            True,
            id="pod-martian",
        ),
        # The martian lines a 6.8 kernel and a 7.0 kernel log.
        ("IPv4: martian source 10.0.0.1 from 10.0.0.89, on dev eno1", False),
        ("IPv4: martian source (src=10.0.0.89, dst=10.0.0.1, dev=enp88s0)", False),
        ("IPv4: martian source (src=10.42.1.5, dst=255.255.255.255, dev=wlo1)", False),
        ("IPv4: martian destination 10.42.0.3 from 10.42.0.4, dev eno1", False),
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
def test_only_a_pod_to_pod_martian_is_dropped(msg: str, dropped: bool):
    (rule,) = [
        line
        for line in shipped_text(HOST, FILTER_DEST).splitlines()
        if "re_match($msg" in line
    ]
    assert '$syslogfacility-text == "kern"' in rule
    (literal,) = re.findall(r're_match\(\$msg, "((?:[^"\\]|\\.)*)"\)', rule)
    (contains,) = re.findall(r'\$msg contains "([^"]*)"', rule)
    pattern = literal.replace("\\\\", "\\")
    assert (re.search(pattern, msg) is not None or contains in msg) == dropped

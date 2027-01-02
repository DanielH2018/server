"""The standby check's decisions, and the verdict its wrapper writes.

The kernel behaviour these decisions rest on needs a root network namespace, which neither CI nor
an agent has. docs/hosts/k3s-node-plane-crons-and-incidents.md says how it was proven.

Run: uv run pytest hosts/components/wifi-standby/tests/test_wifi_standby.py
"""

import dataclasses
import json
import os
import subprocess

import pytest
import wifi_standby
from _host_packages import installed_check_list
from _shell_render import rendered_shell_text
from lib.proc_testing import run, write_exec
from lib.repo_paths import REPO

SCRIPT = rendered_shell_text("components", "wifi-standby", "wifi-standby-check.sh.j2")
CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
SUBJECT = wifi_standby.Subject(
    wired="wired0",
    wifi="wifi0",
    server_ip="192.0.2.15",
    wifi_address="192.0.2.50",
    gateway="192.0.2.1",
    service_addresses=(),
)
CABLE_IN = wifi_standby.State(
    wired_carrier=True,
    arp_filter=True,
    skips_dead_wire=True,
    router_link="wired0",
    wifi_gateway="192.0.2.1",
    router_answers_on_wifi=True,
)
CABLE_OUT = dataclasses.replace(CABLE_IN, wired_carrier=False, router_link="wifi0")


@pytest.mark.parametrize("state", [CABLE_IN, CABLE_OUT], ids=["in", "out"])
def test_a_ready_link_is_clean(state):
    assert wifi_standby.problems(SUBJECT, state) == []


@pytest.mark.parametrize(
    ("state", "change", "problem"),
    [
        (CABLE_IN, {"arp_filter": False}, "arp_filter is not 1"),
        (CABLE_IN, {"skips_dead_wire": False}, "keeps its routes with no carrier"),
        (CABLE_IN, {"router_link": "wifi0"}, "leaves by wifi0, not wired0"),
        (CABLE_OUT, {"router_link": "wired0"}, "leaves by wired0, not wifi0"),
        (CABLE_OUT, {"router_link": None}, "leaves by None, not wifi0"),
        (CABLE_IN, {"wifi_gateway": None}, "no default route through 192.0.2.1"),
        (CABLE_IN, {"router_answers_on_wifi": False}, "does not answer ARP over wifi0"),
    ],
)
def test_a_link_that_could_not_take_over_is_flagged(state, change, problem):
    [found] = wifi_standby.problems(SUBJECT, dataclasses.replace(state, **change))
    assert problem in found


@pytest.mark.parametrize(
    ("wired_carrier", "router_link", "announced"),
    [(True, "wired0", "wired0"), (True, "wifi0", None), (False, "wifi0", "wifi0")],
    ids=["in", "in-routed-wifi", "out"],
)
def test_only_the_link_that_should_carry_the_addresses_announces_them(
    wired_carrier, router_link, announced
):
    assert wifi_standby.announce_link(SUBJECT, wired_carrier, router_link) == announced


def test_service_addresses_expand_to_every_address_in_each_range():
    assert wifi_standby.expand("192.0.2.9 192.0.2.254-192.0.3.1") == (
        "192.0.2.9",
        "192.0.2.254",
        "192.0.2.255",
        "192.0.3.0",
        "192.0.3.1",
    )
    assert wifi_standby.expand("") == ()


def test_an_address_that_left_the_list_is_released():
    held = [{"dst": "192.0.2.240"}, {"dst": "192.0.2.247"}]
    calls = []

    def ip(*args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(held), "")

    subject = dataclasses.replace(SUBJECT, service_addresses=("192.0.2.240",))
    assert wifi_standby.hold_routes(subject, ip) == []
    assert [c[3] for c in calls if c[:2] == ("route", "del")] == ["192.0.2.247"]


def test_only_a_reply_from_the_probed_address_counts():
    card, router = b"\x02" + b"\0" * 5, (b"\x02" + b"\1" * 5, "192.0.2.1")
    asked = (card, "192.0.2.50")
    reply = wifi_standby.frame(wifi_standby.REPLY, router, asked)
    assert wifi_standby.is_reply_from(reply, "192.0.2.1")
    assert not wifi_standby.is_reply_from(reply, "192.0.2.2")
    request = wifi_standby.frame(wifi_standby.REQUEST, router, asked)
    assert not wifi_standby.is_reply_from(request, "192.0.2.1")
    assert not wifi_standby.is_reply_from(reply[:41], "192.0.2.1")


@pytest.mark.parametrize(("helper_rc", "success"), [(0, "1"), (1, "0")])
def test_the_verdict_is_the_helpers_exit_and_the_unit_still_succeeds(
    tmp_path, helper_rc, success
):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / CHECK_LIB.name).write_text(CHECK_LIB.read_text())
    write_exec(lib / "wifi-standby", f"#!/bin/sh\nexit {helper_rc}\n")
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    result = run(
        [str(write_exec(tmp_path / "check", SCRIPT))],
        env={
            **os.environ,
            "HOMELAB_LIB_DIR": str(lib),
            "TEXTFILE_DIR": str(textfile),
            "CHECK_LIST": installed_check_list(tmp_path),
        },
        check=False,
    )
    assert result.returncode == 0, result.stderr
    prom = (textfile / "wifi-standby.prom").read_text()
    assert f'homelab_check_success{{check="wifi-standby"}} {success}\n' in prom

"""daniel-pi0's node_exporter unit reads the textfile directory and the NIC the alerts use.

homelab-updater writes `homelab_host.prom` into the directory and never creates it.

Run: uv run pytest hosts/tests/pi/test_pi_node_exporter_host_unit.py
"""

import re
from functools import partial

from _host_packages import shipped_text
from lib.estate import REPO_INVENTORY
from renderer.renderer_lib.context import render_context

UNIT = "/usr/lib/systemd/system/node_exporter.service"
TMPFILES = "/usr/lib/tmpfiles.d/homelab-node-exporter.conf"
# The directory the producer metric contract describes.
TEXTFILE_DIR = "/var/lib/node-exporter-textfile"


_shipped = partial(shipped_text, "daniel-pi0")


def test_netclass_keeps_the_lan_nic_and_skips_loopback() -> None:
    flag = re.search(r"--collector\.netclass\.ignored-devices=(\S+)", _shipped(UNIT))
    assert flag, "the unit sets no netclass device filter"
    ignored = re.compile(flag.group(1))
    kept = {"enx000ec6ac2fc4", "wlan0"}
    skipped = {"lo"}
    assert {d for d in kept | skipped if not ignored.search(d)} == kept


def test_the_unit_runs_the_binary_homelab_tools_installs() -> None:
    assert re.search(
        r"^ExecStart=/usr/lib/homelab/bin/node-exporter ", _shipped(UNIT), re.M
    )


def textfile_dir_problems(tmpfiles: str, unit: str, sys_user: str) -> list[str]:
    """Why the package's textfile directory breaks the producer metric contract, if it does."""
    lines = [
        ln.split()
        for ln in tmpfiles.splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    ours = [ln for ln in lines if ln[1:2] == [TEXTFILE_DIR]]
    if len(ours) != 1:
        return [f"{len(ours)} tmpfiles lines create {TEXTFILE_DIR}, not one"]
    kind, _, mode, owner, group = ours[0][:5]
    problems = [
        f"{what} is {got!r}, not {want!r}"
        for what, got, want in (
            ("type", kind, "d"),
            ("mode", mode, "2775"),
            ("owner", owner, "root"),
            ("group", group, sys_user),
        )
        if got != want
    ]
    if f"ExecStartPre=+/usr/bin/systemd-tmpfiles --create {TMPFILES}" not in unit:
        problems.append("the unit does not create the directory before it starts")
    return problems


def test_the_package_creates_the_textfile_directory_with_m3s_owner_and_mode() -> None:
    sys_user = render_context(None, "daniel-pi0", inventory=REPO_INVENTORY)["sys_user"]
    unit = _shipped(UNIT)
    assert textfile_dir_problems(_shipped(TMPFILES), unit, sys_user) == []
    assert re.search(
        rf"--collector\.textfile\.directory={re.escape(TEXTFILE_DIR)}\s", unit
    )


def test_a_textfile_directory_without_the_group_write_bit_is_flagged() -> None:
    line = f"d {TEXTFILE_DIR} 0755 root ubuntu -\n"
    unit = f"ExecStartPre=+/usr/bin/systemd-tmpfiles --create {TMPFILES}\n"
    assert textfile_dir_problems(line, unit, "ubuntu") == ["mode is '0755', not '2775'"]
    assert textfile_dir_problems(line.replace("0755", "2775"), "", "ubuntu") == [
        "the unit does not create the directory before it starts"
    ]

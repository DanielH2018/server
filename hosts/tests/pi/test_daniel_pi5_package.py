"""What `homelab-daniel-pi5` alone ships: its k3s settings, its card check and its boot clock.

Run: uv run pytest hosts/tests/pi/test_daniel_pi5_package.py
"""

import re

import pytest
from _host_packages import installed_check_list
from _helpers import REPO
from _host_packages import package, shipped_text

from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import fake_bin, path_with, run, write_exec

HOST = "daniel-pi5"
CONFIG = "/etc/rancher/k3s/config.yaml.d/50-homelab.yaml"
VXLAN = "allow from {} to any port 8472 proto udp"


def _k3s_config(host: str) -> dict:
    return as_object(yaml_fast.safe_load(shipped_text(host, CONFIG)), CONFIG)


def test_it_joins_tainted_and_daniel_server_joins_with_no_taint():
    assert _k3s_config(HOST)["node-taint"] == [f"homelab/host={HOST}:NoSchedule"]
    assert "node-taint" not in _k3s_config("daniel-server")


def test_the_two_agents_admit_each_others_vxlan():
    for host, peer in ((HOST, "daniel-server"), ("daniel-server", HOST)):
        address = re.search(
            r'^node-ip: "(.+)"$', shipped_text(peer, CONFIG), re.MULTILINE
        )
        assert address
        kept = {rule["spec"] for rule in package(host).ufw_rules if rule["keep"]}
        assert VXLAN.format(address[1]) in kept, host


@pytest.mark.parametrize(
    ("count", "success"), [("0", "1"), ("3", "0"), (None, "0")], ids=str
)
def test_the_card_check_passes_only_on_a_count_of_zero(tmp_path, count, success):
    script = tmp_path / "sd-card-health"
    write_exec(script, shipped_text(HOST, "/usr/lib/homelab/sd-card-health"))
    bin_dir = fake_bin(tmp_path)
    write_exec(bin_dir / "findmnt", "#!/bin/sh\necho /dev/mmcblk0p2\n")
    counter = tmp_path / "ext4" / "mmcblk0p2" / "errors_count"
    counter.parent.mkdir(parents=True)
    if count is not None:
        counter.write_text(f"{count}\n")

    result = run(
        [str(script)],
        env={
            "PATH": path_with(bin_dir),
            "HOMELAB_LIB_DIR": str(REPO / "hosts/components/check-lib/files"),
            "EXT4_SYSFS": str(tmp_path / "ext4"),
            "TEXTFILE_DIR": str(tmp_path),
            "CHECK_LIST": installed_check_list(tmp_path),
        },
    )

    assert result.returncode == 0, result.stderr
    prom = (tmp_path / "sd-card-health.prom").read_text()
    assert f'homelab_check_success{{check="sd-card-health"}} {success}\n' in prom


def test_the_saved_clock_is_set_before_any_calendar_timer_starts():
    """systemd orders calendar timers after time-set.target; a later `-s` would start them all."""
    dropin = shipped_text(
        HOST, "/usr/lib/systemd/system/chrony.service.d/50-homelab.conf"
    ).splitlines()
    assert {"Wants=time-set.target", "Before=time-set.target"} <= set(dropin)
    # An `EnvironmentFile=` left in place overrides `Environment=`.
    cleared = dropin.index("EnvironmentFile=")
    assert dropin[cleared + 1] == 'Environment="DAEMON_OPTS=-F 1 -s"'
    # A restart by reconcile would run `-s` on a clock that is already right.
    assert package(HOST).policies["chrony.service"] == "manual"

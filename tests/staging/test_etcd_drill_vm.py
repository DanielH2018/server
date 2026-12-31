#!/usr/bin/env python3
"""The full etcd restore drill's throwaway guest, its cron, and the alarm derived from it.

hosts/components/hypervisor builds a transient libvirt guest per run and drives
files/etcd-drill-guest-run.sh inside it. Three things here can drift silently and each
reads green from every other gate:

- the guest's MAC and the staging network's DHCP reservation for it (a mismatch boots a guest
  on a dynamic lease, and the orchestrator waits on an address nothing answers);
- the drill's deadline and the schedule it is sized for, both in the `etcd-restore-drill-vm`
  entry of component.yml (a deadline shorter than the period pages every week for nothing; one far longer lets a dead
  drill sit green for a year);
- the timer's shape: root, armed by the flag, weekly cadence, off every backup window.

This guest is the only one on the staging network, so
these checks are also what holds the network template to a shape a guest can actually use. Run:
uv run pytest tests/staging/test_etcd_drill_vm.py
"""

import re
import xml.etree.ElementTree as ET

import os
from pathlib import Path
import _host_packages
import pytest

from lib.estate import shared_vars
from lib import yaml_fast
from lib.json_types import as_object
from jinja2 import Undefined
from lib.proc_testing import run, write_exec
from lib.guard_jinja_env import make_env, register_ansible_filters, template_env
from _helpers import REPO
from _setup_render import component_check
from _shell_render import rendered_shell_text


ROLE = REPO / "hosts" / "components" / "hypervisor"
STUB_SSH_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI0000000000000000000000000000 stub"


def _group_vars() -> dict:
    return shared_vars()


def _vars() -> dict:
    merged: dict = as_object(
        yaml_fast.safe_load((ROLE / "defaults" / "main.yml").read_text()),
        "defaults/main.yml",
    )
    all_vars = _group_vars()
    merged["sys_user"] = all_vars["sys_user"]
    env = register_ansible_filters(make_env(undefined_cls=Undefined))
    for key in (
        "hypervisor_etcd_drill_vm_disk",
        "hypervisor_etcd_drill_vm_xml",
        "hypervisor_etcd_drill_agent_disk",
        "hypervisor_etcd_drill_agent_xml",
        "hypervisor_etcd_drill_vm_seed_dir",
        "hypervisor_etcd_drill_vm_seed",
        "hypervisor_etcd_drill_vm_hostkey",
        "hypervisor_etcd_drill_share_dir",
    ):
        merged[key] = env.from_string(merged[key]).render(**merged)
    return merged


def _render(name: str) -> str:
    env = template_env(ROLE, undefined_cls=Undefined)
    return env.get_template(f"templates/{name}").render(**_vars())


# Each drill guest's domain template and the defaults prefix that names its own values.
GUESTS = pytest.mark.parametrize(
    "template, prefix",
    [
        ("etcd-drill-vm.xml.j2", "hypervisor_etcd_drill_vm"),
        ("etcd-drill-agent-vm.xml.j2", "hypervisor_etcd_drill_agent"),
    ],
)


def _element(parent: ET.Element, path: str) -> ET.Element:
    """The element at `path`, failing with the missing path rather than a NoneType error."""
    found = parent.find(path)
    assert found is not None, f"no {path} element in the rendered XML"
    return found


@GUESTS
def test_each_drill_guest_renders_as_a_kvm_domain_with_its_own_disks(template, prefix):
    v = _vars()
    root = ET.fromstring(_render(template))
    assert root.tag == "domain" and root.get("type") == "kvm"
    assert root.findtext("name") == v[f"{prefix}_hostname"]
    assert (
        _element(root, "./devices/interface/mac").get("address") == v[f"{prefix}_mac"]
    )
    sources = {
        _element(d, "source").get("file") for d in root.findall("./devices/disk")
    }
    assert sources == {
        v[f"{prefix}_disk"],
        v["hypervisor_etcd_drill_vm_seed"],
    }
    assert v[f"{prefix}_disk"] != v["hypervisor_base_image_path"], (
        "the drill guest must not boot the shared base image directly — the orchestrator "
        "deletes its disk on every exit, which would destroy the pinned download"
    )


def test_the_two_drill_guests_keep_their_own_fixed_uuid():
    """libvirt keeps one AppArmor file per UUID, so a UUID made per run leaves one behind."""
    uuids = [
        ET.fromstring(_render(template)).findtext("uuid")
        for template in ("etcd-drill-vm.xml.j2", "etcd-drill-agent-vm.xml.j2")
    ]
    assert all(uuids), uuids
    assert len(set(uuids)) == 2, "libvirt refuses a second guest under one UUID"


def test_the_drill_guest_mac_matches_its_dhcp_reservation():
    v = _vars()
    domain_mac = _element(
        ET.fromstring(_render("etcd-drill-vm.xml.j2")), "./devices/interface/mac"
    ).get("address")
    net = ET.fromstring(_render("staging-network.xml.j2"))
    reservations = {h.get("mac"): h.get("ip") for h in net.findall("./ip/dhcp/host")}
    assert reservations.get(domain_mac) == v["hypervisor_etcd_drill_vm_ip"], (
        f"the drill guest's MAC {domain_mac} has no reservation at {v['hypervisor_etcd_drill_vm_ip']}; "
        f"reservations: {reservations}"
    )


def test_the_staging_network_pins_the_live_uuid():
    """`net-define` under any other UUID refuses on the name, which failed an apply."""
    net = ET.fromstring(_render("staging-network.xml.j2"))
    assert net.findtext("uuid") == "255b2bc3-f6fa-4a2f-9d0c-8c14507eb82a"


def _prepare(tmp_path) -> tuple[Path, Path]:
    """Run the rendered etcd-drill-prepare under a scratch root, with its tools stubbed."""
    v = _vars()
    root = tmp_path / "root"
    share = root / v["hypervisor_etcd_drill_share_dir"].lstrip("/")
    share.mkdir(parents=True)
    (share / "user-data.in").write_text(_render("etcd-drill-user-data.j2"))
    (share / "meta-data").write_text(_render("etcd-drill-meta-data.j2"))
    pub = root / "home" / v["sys_user"] / ".ssh" / "id_ed25519.pub"
    pub.parent.mkdir(parents=True)
    pub.write_text(STUB_SSH_KEY + "\n")
    image = root / v["hypervisor_base_image_path"].lstrip("/")
    image.parent.mkdir(parents=True)
    image.write_text("image")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    calls = tmp_path / "calls"
    write_exec(
        stubs / "virsh", f'#!/bin/sh\necho "virsh $*" >> {calls}\necho "Active: yes"\n'
    )
    write_exec(
        stubs / "xorriso", f'#!/bin/sh\necho "xorriso $*" >> {calls}\ntouch "$4"\n'
    )
    write_exec(stubs / "chgrp", "#!/bin/sh\n")
    write_exec(stubs / "curl", f'#!/bin/sh\necho "curl" >> {calls}\n')
    # The stub drains stdin: under pipefail, `echo | sha256sum` fails at random on SIGPIPE otherwise.
    write_exec(stubs / "sha256sum", "#!/bin/sh\ncat > /dev/null\nexit 0\n")
    write_exec(
        stubs / "ssh-keygen",
        f'#!/bin/sh\necho "ssh-keygen" >> {calls}\n'
        'while [ "$1" != "-f" ]; do shift; done\n'
        'printf "PRIVATE-1\\nPRIVATE-2\\n" > "$2"\necho HOSTPUB > "$2.pub"\n',
    )
    script = tmp_path / "prepare"
    write_exec(
        script,
        rendered_shell_text("components", "hypervisor", "etcd-drill-prepare.sh.j2"),
    )
    result = run(
        [str(script)],
        env={"HOMELAB_ROOT": str(root), "PATH": os.environ["PATH"]},
        stub_bin=stubs,
    )
    assert result.returncode == 0, result.stderr
    return root, calls


def test_prepare_fills_the_seed_with_the_hosts_keys_and_builds_the_iso(tmp_path):
    root, calls = _prepare(tmp_path)
    v = _vars()
    seed_dir = root / v["hypervisor_etcd_drill_vm_seed_dir"].lstrip("/")
    doc: dict = as_object(
        yaml_fast.safe_load((seed_dir / "user-data").read_text()), "user-data"
    )
    assert doc["users"][0]["ssh_authorized_keys"] == [STUB_SSH_KEY]
    assert doc["ssh_genkeytypes"] == ["ed25519"]
    assert doc["ssh_keys"]["ed25519_private"] == "PRIVATE-1\nPRIVATE-2\n"
    assert doc["ssh_keys"]["ed25519_public"] == "HOSTPUB"
    assert doc["ssh_pwauth"] is False
    assert (seed_dir / "user-data").stat().st_mode & 0o777 == 0o600
    called = calls.read_text()
    assert "-volid cidata" in called
    assert "net-destroy default" in called
    # A guest's interface names the filter, so a run without it must stop before the network exists.
    order = ["nwfilter-define", "net-define", "net-autostart staging --disable"]
    places = [called.index(verb) for verb in order]
    assert places == sorted(places), called


def test_prepare_refuses_a_base_image_that_differs_from_the_pin(tmp_path):
    """The guest is built only from the reviewed image, so a mismatch stops the run."""
    _prepare(tmp_path)
    root = tmp_path / "root"
    write_exec(tmp_path / "bin" / "sha256sum", "#!/bin/sh\ncat > /dev/null\nexit 1\n")
    result = run(
        [str(tmp_path / "prepare")],
        env={"HOMELAB_ROOT": str(root), "PATH": os.environ["PATH"]},
        stub_bin=tmp_path / "bin",
    )
    assert result.returncode == 1
    assert "differs from the pin" in result.stderr


def _orchestrator_text() -> str:
    """The orchestrator as the shared accessor renders it.

    `_fence_probe.rendered_orchestrator` renders the same template a second way, with
    `hostvars` repointed at three real hosts, for a test whose subject IS a rendered dial
    target. The tests below never touch one of those lines (lifecycle verbs, the host-key
    pins), so the accessor's plain render is enough —
    don't collapse the two into one read.
    """
    return rendered_shell_text(
        "components", "hypervisor", "etcd-restore-drill-vm.sh.j2"
    )


def test_the_orchestrator_never_defines_the_guest():
    """A defined domain would outlive the run, and the disk it names is deleted on exit."""
    script = _orchestrator_text()
    assert " create " in script and '"${VIRSH[@]}" create' in script
    assert "virsh define" not in script and '"${VIRSH[@]}" define' not in script
    assert "autostart" not in script


def test_the_orchestrator_pins_the_guest_host_key():
    script = _orchestrator_text()
    assert "StrictHostKeyChecking=yes" in script
    assert "StrictHostKeyChecking=no" not in script
    assert "HostKeyAlgorithms=ssh-ed25519" in script


def test_the_timer_is_armed_by_the_flag_and_runs_the_cron_strings_slot():
    package = _host_packages.package("daniel-server")
    timer = package.files["/usr/lib/systemd/system/homelab-etcd-restore-drill.timer"][
        0
    ].decode()
    assert "OnCalendar=Tue *-*-* 15:20:00" in timer
    assert (
        "/usr/lib/systemd/system/timers.target.wants/homelab-etcd-restore-drill.timer"
        in package.links
    )
    component: dict = as_object(
        yaml_fast.safe_load((ROLE / "component.yml").read_text()), "component.yml"
    )
    assert component["enable"]["homelab-etcd-restore-drill.timer"]["when"] == (
        "hypervisor_etcd_drill_armed"
    )
    service = package.files[
        "/usr/lib/systemd/system/homelab-etcd-restore-drill.service"
    ][0].decode()
    assert "User=" not in service, "virsh and the root-only env files need root"


def test_the_drill_deadline_is_derived_from_the_cadence():
    """Longer than the longest possible gap between runs, shorter than two of them."""
    check = component_check("hypervisor", "etcd-restore-drill-vm")
    weekly = re.fullmatch(r"(\w{3}) \*-\*-\* (\d\d):\d\d:00", check["on_calendar"])
    assert weekly, "expected one weekday a week"
    assert weekly[1] != "Sun", "the weekly reboot and the weekly backups run on Sunday"
    assert int(weekly[2]) not in range(2, 7), "the backup window on daniel-box"
    longest_gap_s = 7 * 86400
    deadline = check["deadline_s"]
    assert longest_gap_s < deadline < 2 * longest_gap_s, (
        f"deadline_s={deadline}: below {longest_gap_s} it pages every week; above "
        f"{2 * longest_gap_s} a dead drill sits green for a whole extra cycle"
    )


def test_every_path_the_scripts_read_is_a_path_the_package_installs():
    """The `dst:` values are literals, so a drift would first fail the drill at its next run."""
    package = _host_packages.package("daniel-server")
    v = _vars()
    env = register_ansible_filters(make_env(undefined_cls=Undefined))
    share = v["hypervisor_etcd_drill_share_dir"]
    wanted = {
        env.from_string(v[key]).render(**v)
        for key in (
            "hypervisor_etcd_drill_runner_path",
            "hypervisor_etcd_drill_prepare_path",
            "hypervisor_etcd_drill_guest_script_path",
            "hypervisor_etcd_drill_vm_xml",
            "hypervisor_etcd_drill_agent_xml",
            "hypervisor_suc_rehearsal_helper_path",
            "hypervisor_suc_rehearsal_guest_script_path",
            "hypervisor_bootstrap_drill_guest_script_path",
        )
    } | {
        f"{share}/{name}"
        for name in (
            "user-data.in",
            "meta-data",
            "staging-nwfilter.xml",
            "staging-network.xml",
        )
    }
    assert wanted <= set(package.files), wanted - set(package.files)
    assert v["hypervisor_etcd_drill_s3_env"] in package.links

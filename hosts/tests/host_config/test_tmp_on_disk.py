"""/tmp is on the root filesystem, and each boot empties it.

Run: uv run pytest hosts/tests/host_config/test_tmp_on_disk.py
"""

import shutil

import pytest
from _host_packages import package, shipped_text
from lib.proc_testing import run

MOUNT_DROP_IN = "/usr/lib/systemd/system/tmp.mount.d/50-homelab-tmp-on-disk.conf"
SETUP_DROP_IN = "/usr/lib/systemd/system/systemd-tmpfiles-setup.service.d/50-homelab-tmp-on-disk.conf"
EMPTY = "/usr/lib/homelab/tmp-empty.conf"
NODES = ("daniel-box", "daniel-server")


@pytest.mark.parametrize("host", NODES)
def test_the_next_boot_skips_the_memory_mount(host: str):
    assert "\n[Unit]\nConditionPathExists=!/\n" in shipped_text(host, MOUNT_DROP_IN)
    assert package(host).activations[MOUNT_DROP_IN] == "reboot"


@pytest.mark.parametrize("boot", [True, False])
@pytest.mark.parametrize("host", NODES)
def test_the_setup_unit_empties_tmp_at_boot_only(host: str, boot: bool, tmp_path):
    """The shipped ExecStartPre=, run against a scratch root.

    /tmp/user holds TMPDIR, and another package's tmpfiles.d line names it, so the removal
    reaches it only while the shipped file is applied alone.
    """
    tmpfiles = shutil.which("systemd-tmpfiles")
    if tmpfiles is None:
        pytest.skip("systemd-tmpfiles is not installed")
    drop_in = shipped_text(host, SETUP_DROP_IN)
    command = drop_in.partition("\nExecStartPre=-/usr/bin/")[2].split()
    assert command == ["systemd-tmpfiles", "--boot", "--remove", EMPTY]
    conf = tmp_path / "tmp-empty.conf"
    conf.write_text(shipped_text(host, EMPTY))
    root = tmp_path / "root"
    named_elsewhere = root / "usr/lib/tmpfiles.d/user.conf"
    named_elsewhere.parent.mkdir(parents=True)
    named_elsewhere.write_text("d /tmp/user 0711 root root -\n")
    left = root / "tmp/user/1000/leftover"
    kept = root / "var/tmp/kept"
    for path in (left, kept):
        path.parent.mkdir(parents=True)
        path.write_text("x")
    flags = command[1:-1] if boot else ["--remove"]
    run([tmpfiles, f"--root={root}", *flags, str(conf)], check=True)
    assert left.exists() is not boot
    assert kept.exists()

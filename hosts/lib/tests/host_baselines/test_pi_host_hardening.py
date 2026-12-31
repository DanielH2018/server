"""The Pi's host baseline as the `host-hardening` component.

These tests hold visudo's reading of the sudoers file, apt's reading of the conffile option and
the packages the Pi depends on. `test_shared_host_baseline.py` holds the apport and
lxd drop-ins that every host ships.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_host_hardening.py
"""

import shutil
import subprocess
from pathlib import Path

import _host_packages
import pytest
from renderer.renderer_lib import host as host_mode

SUDOERS = "/etc/sudoers.d/10-timestamp"
KEEP_CONFFILES = "/etc/apt/apt.conf.d/53homelab-keep-conffiles"
# Where each visudo lives: the alternatives symlink, classic sudo's beside sudo-rs, sudo-rs's.
VISUDO_PATHS = ("/usr/sbin/visudo", "/usr/sbin/visudo.ws", "/usr/lib/cargo/bin/visudo")
# `Install required packages`, `Install Raspberry Pi-specific packages` and `Install auditd`.
INSTALLED = {
    *("unzip", "unattended-upgrades", "update-notifier-common"),
    *("libpam-tmpdir", "debsums", "jq", "linux-raspi", "wireguard", "auditd"),
}


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def _visudo(implementation: str) -> str | None:
    """The path of the visudo whose `--version` opens with `implementation`, if one is here."""
    for path in VISUDO_PATHS:
        if not Path(path).exists():
            continue
        version = subprocess.run(
            [path, "--version"], capture_output=True, text=True, check=False, timeout=60
        ).stdout
        if version.split(" ", 1)[0] == implementation:
            return path
    return None


# Classic sudo prints `visudo.ws version` beside sudo-rs.
@pytest.mark.parametrize("implementation", ["visudo.ws", "visudo-rs"])
def test_visudo_accepts_the_sudoers_file_and_rejects_a_broken_copy(
    package, tmp_path, implementation
):
    visudo = _visudo(implementation)
    if visudo is None:
        pytest.skip(f"no {implementation} here")
    good = tmp_path / "10-timestamp"
    good.write_bytes(package.files[SUDOERS][0])
    good.chmod(0o440)
    check = [visudo, "-cf"]
    assert subprocess.run([*check, str(good)], check=False, timeout=60).returncode == 0
    broken = tmp_path / "broken"
    broken.write_bytes(package.files[SUDOERS][0] + b"Defaults =\n")
    broken.chmod(0o440)
    assert (
        subprocess.run([*check, str(broken)], check=False, timeout=60).returncode != 0
    )


@pytest.mark.skipif(not shutil.which("apt-config"), reason="needs apt's apt-config")
def test_apt_parses_the_conffile_option_unattended_upgrade_requires(package, tmp_path):
    # Without --force-confold or --force-confnew, unattended-upgrade skips a package whose conffile
    # would prompt.
    conf = tmp_path / "keep.conf"
    conf.write_bytes(package.files[KEEP_CONFFILES][0])
    dump = subprocess.run(
        ["apt-config", "-c", str(conf), "dump"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    assert 'DPkg::Options:: "--force-confold";' in dump


def test_the_package_depends_on_what_the_package_tasks_installed(package):
    assert INSTALLED <= set(package.depends)

"""The pins `hosts/bootstrap-host.sh` embeds equal the files they copy, and Renovate bumps both.

nfpm and uv are blocks of `hosts/packages/homelab-tools/package.yml`, copied byte for byte. The
k3s pin is three keys of the `system-upgrade` role's defaults. A bump of one side alone is the
failure: a host rebuilt from the script would install a tool or a k3s that the packages and the
SUC Plans no longer name.

Run: uv run pytest hosts/lib/tests/bootstrap/test_bootstrap_host_pins.py
"""

import re

from _bootstrap_host import group
from lib.inventory_lists import host_vars_file
from lib.repo_paths import ESTATE_VARS, REPO

SCRIPT = (REPO / "hosts" / "bootstrap-host.sh").read_text()
TOOLS = (REPO / "hosts" / "packages" / "homelab-tools" / "package.yml").read_text()
DEFAULTS = (REPO / "k8s/roles/system-upgrade/defaults/main.yml").read_text()


def script_pins(script: str) -> str:
    """The nfpm and uv blocks the script embeds, between its heredoc markers."""
    match = re.search(r"<< 'EOF'\n(.*?)\nEOF\n", script, re.DOTALL)
    assert match, "the script no longer embeds a pins heredoc"
    return match[1]


def package_pins(package: str) -> str:
    """The nfpm and uv blocks of homelab-tools' package.yml, without the comments between them."""
    start = re.search(r"^  nfpm:\n", package, re.MULTILINE)
    assert start, "package.yml carries no nfpm block"
    tail = package[start.start() :].splitlines()
    return "\n".join(line for line in tail if not line.startswith("  #"))


def test_the_sys_user_and_swap_file_equal_the_inventory():
    estate_vars = ESTATE_VARS.read_text()
    pi_vars = host_vars_file("daniel-pi0").read_text()
    for name, value in (
        ("SYS_USER", group(r"^sys_user: (\S+)", estate_vars, re.MULTILINE)),
        ("PI_SWAPFILE", group(r"^pi_swapfile_path: (\S+)", pi_vars, re.MULTILINE)),
        ("PI_SWAPFILE_SIZE", group(r"^pi_swapfile_size: (\S+)", pi_vars, re.MULTILINE)),
    ):
        assert group(rf"^{name}=(\S+)$", SCRIPT, re.MULTILINE) == value.strip("\"'"), (
            name
        )


def k3s_pins(defaults: str) -> tuple[str, ...]:
    version = group(r"^k3s_version: (\S+)", defaults, re.MULTILINE)
    url = group(r'^k3s_install_script_url: "(.+?)"', defaults, re.MULTILINE)
    sha = group(r"^k3s_install_script_sha256: (\w+)", defaults, re.MULTILINE)
    # suc_rehearsal.py fills the same template the same way.
    return version, url.replace("{{ k3s_version }}", version), sha


def script_k3s(script: str) -> tuple[str, ...]:
    keys = ("K3S_VERSION", "K3S_INSTALL_URL", "K3S_INSTALL_SHA256")
    return tuple(group(rf"^{key}=(\S+)$", script, re.MULTILINE) for key in keys)


def test_the_embedded_nfpm_and_uv_blocks_equal_the_packages():
    assert script_pins(SCRIPT) == package_pins(TOOLS)


def test_the_embedded_k3s_pin_equals_the_system_upgrade_defaults():
    assert script_k3s(SCRIPT) == k3s_pins(DEFAULTS)

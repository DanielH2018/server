"""The rendered `hardware-watchdog` component: systemd feeds the chip that resets a hung Pi.

Run: uv run pytest hosts/lib/tests/components/test_hardware_watchdog_component.py
"""

import re

import pytest

from renderer.renderer_lib import host as host_mode

CONF = "/usr/lib/systemd/system.conf.d/60-homelab-watchdog.conf"
CHIP_LIMIT_S = 16  # The BCM2835 driver writes the timeout modulo this.
REFRESH_S = 8  # The kernel refreshes the chip this often while the timeout runs.


def resets_a_healthy_pi(timeout_s: int) -> bool:
    """Whether the chip can run out between two of the kernel's refreshes."""
    return timeout_s % CHIP_LIMIT_S <= REFRESH_S


@pytest.mark.parametrize("host", ["daniel-pi0", "daniel-pi5"])
def test_the_chip_outlasts_the_kernels_refresh_on_each_pi(host):
    text = host_mode.render_host(host).files[CONF][0].decode()
    timeouts = dict(re.findall(r"^(\w+)WatchdogSec=(\d+)$", text, re.M))
    assert set(timeouts) == {"Runtime", "Reboot"}
    assert not any(resets_a_healthy_pi(int(value)) for value in timeouts.values())


@pytest.mark.parametrize("timeout_s", [120, 240, 600, 900])
def test_a_timeout_that_leaves_the_chip_too_little_is_flagged(timeout_s):
    assert resets_a_healthy_pi(timeout_s)

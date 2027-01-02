"""The rendered `secret-rotation` component: the daily audit.

The script's behaviour is run against stubs in `hosts/tests/`. These tests hold the units that run
the script, which load no credential, and the audit's rerun at boot.

Run: uv run pytest hosts/lib/tests/components/test_secret_rotation_component.py
"""

import re
from datetime import date, timedelta

import pytest
from _calendar_fires import calendar_fires
from _secret_rotation_package import LIB, UNITS, render_fixture, text

from _reboot_mute import MINUTES_PER_DAY, mute_minutes
from lib.estate import REPO_INVENTORY
from renderer.renderer_lib.context import render_context

SUNDAY = date(2026, 11, 1)


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    return render_fixture(tmp_path_factory.mktemp("daniel-box"), ("secret-rotation",))


def test_the_service_runs_its_script_as_sys_user_with_no_credential(package):
    user = render_context(None, "daniel-box", inventory=REPO_INVENTORY)["sys_user"]
    service = text(package, f"{UNITS}/homelab-secret-rotation-audit.service")
    assert f"User={user}\n" in service
    assert f"ExecStart={LIB}/secret-rotation-audit\n" in service
    assert "LoadCredential=" not in service
    assert "Wants=network-online.target\n" in service


def test_the_audit_reruns_while_red_and_a_boot_unit_covers_a_reboot(package):
    service = text(package, f"{UNITS}/homelab-secret-rotation-audit.service")
    assert "Restart=on-failure\nRestartSec=30min\n" in service
    assert "secret-rotation-audit.down" in service
    boot = text(package, f"{UNITS}/homelab-secret-rotation-audit-boot.service")
    assert (
        "ConditionPathExists=/var/lib/homelab/check/secret-rotation-audit.down" in boot
    )
    assert "start --no-block homelab-secret-rotation-audit.service" in boot
    assert "homelab-secret-rotation-audit-boot.service" in package.enable_links()
    timer = text(package, f"{UNITS}/homelab-secret-rotation-audit.timer")
    assert "Persistent=true\n" in timer


def _audit_fires(package) -> list[int]:
    """The minutes of one week, from Sunday 00:00 UTC, at which the audit timer fires."""
    timer = text(package, f"{UNITS}/homelab-secret-rotation-audit.timer")
    [calendar] = re.findall(r"^OnCalendar=(.+)$", timer, re.M)
    fires = [
        day * MINUTES_PER_DAY + second // 60
        for day in range(7)
        for second in calendar_fires(calendar, SUNDAY + timedelta(days=day))
    ]
    assert fires, f"OnCalendar={calendar} fires on no day of the week"
    return fires


def test_the_audit_fires_outside_the_weekly_reboot_mute(package):
    """A verdict written inside Alertmanager's `weekly-reboot` mute pages only once it closes."""
    assert not mute_minutes().intersection(_audit_fires(package))

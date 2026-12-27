"""The check PiWatchdogFailed reads is down while watchdog.service is stopped, and for a day after it reboots daniel-pi0.

Run: uv run pytest hosts/tests/pi/test_pi_watchdog_alert.py
"""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from _host_packages import package, shipped_text
from _pi_health import run_script
from lib.proc_testing import fake_bin, run

STATE_DIR = "/var/lib/pi-health"
NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)

# `systemctl is-active`: the state on stdout, and exit 0 only for active.
SYSTEMCTL_STUB = """\
#!/usr/bin/env bash
[ "$*" = "is-active watchdog.service" ] || exit 64
echo "$STUB_WATCHDOG_STATE"
[ "$STUB_WATCHDOG_STATE" = active ]
"""

# The script reads the time as `date +%s`; every other call reaches the real date.
DATE_STUB = f"""\
#!/bin/sh
[ "$*" = +%s ] && exec echo {int(NOW.timestamp())}
exec /usr/bin/date "$@"
"""


def _success(tmp_path: Path, state: str) -> tuple[float, str]:
    """The success value and the health log of one run with watchdog.service in `state`."""
    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)
    series, health_log = run_script(
        "pi-watchdog-health",
        tmp_path,
        repoint={STATE_DIR: state_dir},
        env={"STUB_WATCHDOG_STATE": state},
        systemctl=SYSTEMCTL_STUB,
        date=DATE_STUB,
    )
    return series["homelab_check_success"], health_log


@pytest.mark.parametrize(
    ("state", "expected"), [("inactive", 0), ("failed", 0), ("active", 1)]
)
def test_the_check_follows_the_units_state(tmp_path, state, expected):
    assert _success(tmp_path, state)[0] == expected


@pytest.mark.parametrize(
    ("hours_ago", "expected"), [(1, 0), (25, 1)], ids=["last-day", "older"]
)
def test_the_daemons_reboot_reason_is_reported_for_a_day(tmp_path, hours_ago, expected):
    # The unit's own command writes the file, so the test holds its path and format to the reader's.
    logged = NOW - timedelta(hours=hours_ago)
    line = (
        f"{logged.isoformat(timespec='seconds')} daniel-pi0 watchdog[553]: "
        "shutting down the system because of error 24 = 'Too many open files'"
    )
    log_unit = "homelab-pi-watchdog-log.service"
    assert log_unit in package("daniel-pi0").enable_links()
    [command] = re.findall(
        r"^ExecStart=/bin/sh -c '(.+)'$",
        shipped_text("daniel-pi0", f"/usr/lib/systemd/system/{log_unit}"),
        re.M,
    )
    (tmp_path / "state").mkdir()
    command = command.replace("/usr/bin/journalctl", "journalctl")
    followed = run(
        ["sh", "-c", command.replace(STATE_DIR, str(tmp_path / "state"))],
        stub_bin=fake_bin(
            tmp_path / "journal", journalctl=f"cat <<'EOF'\n{line}\nEOF\n"
        ),
        env={"PATH": "/usr/bin:/bin"},
    )
    assert followed.returncode == 0, followed.stderr

    success, health_log = _success(tmp_path, "active")
    assert success == expected
    assert (line in health_log) == (expected == 0)

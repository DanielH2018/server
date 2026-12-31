"""The verdict of the log forwarder's sandbox check, without a container.

CI's `host_packages` job runs the check itself against the installed unit.

Run: uv run pytest scripts/validate/tests/host_cases/test_log_forwarder_check.py
"""

import pytest

from validate.validate_lib import log_forwarder_check as check

CONFIG, SHADOW = check.OFF_LIMITS
HELD = {check.LOG: True, check.AUDIT_LOG: True, CONFIG: False, SHADOW: False}
PUSHED = " ".join(check.SHIPPED.values())


def test_a_confined_forwarder_that_pushed_its_line_is_clean():
    assert check.problems(PUSHED, f"{check.PROFILE} (enforce)\n", HELD, "success") == []


@pytest.mark.parametrize(
    ("pushed", "label", "opened", "problem"),
    [
        *(
            (PUSHED.replace(line, ""), check.PROFILE, HELD, f"pushed no line of {log}")
            for log, line in check.SHIPPED.items()
        ),
        (PUSHED, "unconfined\n", HELD, "runs as 'unconfined'"),
        (PUSHED, check.PROFILE, HELD | {check.LOG: False}, "refuses"),
        (PUSHED, check.PROFILE, HELD | {CONFIG: True}, "admits"),
    ],
    ids=[
        "no-host-line",
        "no-sign-in",
        "no-journal-line",
        "unconfined",
        "log-refused",
        "off-limits-admitted",
    ],
)
def test_a_forwarder_outside_its_sandbox_is_flagged(pushed, label, opened, problem):
    [found] = check.problems(pushed, label, opened, "success")
    assert problem in found


def test_a_forwarder_systemd_had_to_kill_is_flagged():
    [found] = check.problems(PUSHED, check.PROFILE, HELD, "timeout")
    assert "'timeout'" in found

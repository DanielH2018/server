"""The verdict of the log forwarder's sandbox check, without a container.

CI's `host_packages` job runs the check itself against the installed unit.

Run: uv run pytest scripts/validate/tests/host_cases/test_log_forwarder_check.py
"""

import json

import pytest

from validate.validate_lib import log_forwarder_check as check

CONFIG, SHADOW = check.OFF_LIMITS
HELD = {check.LOG: True, check.AUDIT_LOG: True, CONFIG: False, SHADOW: False}
SIGN_IN = json.dumps(check.SIGN_IN)
PUSHED = check.LINE + SIGN_IN


def test_a_confined_forwarder_that_pushed_its_line_is_clean():
    assert check.problems(PUSHED, f"{check.PROFILE} (enforce)\n", HELD) == []


@pytest.mark.parametrize(
    ("pushed", "label", "opened", "problem"),
    [
        (SIGN_IN, check.PROFILE, HELD, f"pushed no line of {check.LOG}"),
        (check.LINE, check.PROFILE, HELD, f"pushed no line of {check.AUDIT_LOG}"),
        (PUSHED, "unconfined\n", HELD, "runs as 'unconfined'"),
        (PUSHED, check.PROFILE, HELD | {check.LOG: False}, "refuses"),
        (PUSHED, check.PROFILE, HELD | {CONFIG: True}, "admits"),
    ],
    ids=[
        "no-host-line",
        "no-sign-in",
        "unconfined",
        "log-refused",
        "off-limits-admitted",
    ],
)
def test_a_forwarder_outside_its_sandbox_is_flagged(pushed, label, opened, problem):
    [found] = check.problems(pushed, label, opened)
    assert problem in found

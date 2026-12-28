"""`AutheliaRepeatedWrongCodes` counts Authelia's refused second-factor attempts and nothing else.

LogQL has no `promtool test rules`, so the rule's own line filter runs here over line shapes.
The lines follow the format strings of Authelia v4.39.28 (`internal/handlers/response.go` and
`handler_sign_totp.go`) as its JSON logger writes them. Names and addresses are documentation
values.

Run: uv run pytest tests/services/alert_rules/test_authelia_log_rule.py
"""

import json
import re

import pytest

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object

LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
ALERT = "AutheliaRepeatedWrongCodes"
THREE_IN_AN_HOUR = re.compile(r"\|~ `([^`]+)` \[1h\]\)\) > 2$")


def _line_filter() -> re.Pattern:
    doc: dict = as_object(yaml_fast.safe_load(LOG_RULES.read_text()), "rules")
    [group] = doc["groups"]
    [rule] = [r for r in group["rules"] if r["alert"] == ALERT]
    found = THREE_IN_AN_HOUR.search(rule["expr"])
    assert found, "the rule no longer counts three lines in an hour"
    return re.compile(found.group(1))


def _line(msg: str, path: str, **extra: str) -> str:
    """One line as logrus writes it: compact JSON with its keys sorted."""
    record = {
        "level": "error",
        "method": "POST",
        "msg": msg,
        "path": path,
        "remote_ip": "203.0.113.7",
        "time": "2026-12-28T15:00:00Z",
        **extra,
    }
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


TOTP = "/api/secondfactor/totp"


@pytest.mark.parametrize(
    "line",
    [
        _line("Unsuccessful TOTP authentication attempt by user 'alex'", TOTP),
        _line(
            "Unsuccessful WebAuthn authentication attempt by user 'alex'",
            "/api/secondfactor/webauthn",
            error="the signature did not verify",
        ),
    ],
    ids=["wrong-one-time-code", "refused-security-key"],
)
def test_a_refused_second_factor_attempt_counts(line):
    assert _line_filter().search(line)


@pytest.mark.parametrize(
    "line",
    [
        _line(
            "Error occurred validating a TOTP authentication for user 'alex': error "
            "occurred satisfying security policies",
            TOTP,
        ),
        _line("Unsuccessful 1FA authentication attempt by user 'alex'", "/api/x"),
        _line(
            "Unsuccessful 1FA authentication attempt by user "
            '\'"msg":"Unsuccessful TOTP authentication attempt\'',
            "/api/firstfactor",
        ),
    ],
    ids=["reused-code", "wrong-password", "phrase-typed-as-a-user-name"],
)
def test_another_authelia_line_does_not_count(line):
    assert not _line_filter().search(line)

"""Verify-by: what the body stores, and how it parses back.

Run: uv run pytest scripts/dev/tests/findings/test_findings_verify.py
"""

import pytest

from dev.findings_lib.issue_model import parse_verify_by, trailer, verify_by_section

LIVE_PROSE = (
    "deploy traefik with a nonexistent traefik_k8s_bouncer_plugin_version and confirm the "
    "container log shows a fresh download attempt on the second and third restart"
)

PARSER_CASES = {
    "unfenced prose, written by the current open": (
        "details" + verify_by_section("Run the drill and read the summary."),
        "Run the drill and read the summary.",
    ),
    "fenced legacy command, written before 2026-09-06": (
        "details\n\n## Verify-by\n```\nuv run pytest scripts/dev\n```\n",
        "uv run pytest scripts/dev",
    ),
    "fenced legacy command with a language tag": (
        "details\n\n## Verify-by\n```bash\nnetworkctl status eno1 | grep -q routable\n```\n",
        "networkctl status eno1 | grep -q routable",
    ),
    "prose spanning several paragraphs": (
        "details" + verify_by_section("First do this.\n\nThen check that."),
        "First do this.\n\nThen check that.",
    ),
    "prose followed by the fingerprint trailer": (
        "details" + verify_by_section(LIVE_PROSE) + trailer("abc123", "session"),
        LIVE_PROSE,
    ),
    "prose followed by another heading": (
        "details" + verify_by_section("Check the log.") + "\n## Notes\nunrelated\n",
        "Check the log.",
    ),
    "a CRLF body from the API": (
        ("details" + verify_by_section("Check the log.")).replace("\n", "\r\n"),
        "Check the log.",
    ),
    "no section at all": ("details\n\n---\nFingerprint: `f`\n", None),
    "an empty body": ("", None),
    "an empty section": ("details\n\n## Verify-by\n\n---\nFingerprint: `f`\n", None),
    "a `deliberately omitted` heading is not a verify-by": (
        "details\n\n## Verify-by, deliberately omitted\n\nAttaching a predicate here would "
        "need the guarantee this issue says nothing provides.\n",
        None,
    ),
}


@pytest.mark.parametrize("name", sorted(PARSER_CASES))
def test_parse_verify_by(name):
    body, expected = PARSER_CASES[name]
    assert parse_verify_by(body) == expected

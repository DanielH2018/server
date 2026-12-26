"""`probe.py` redacts the cast `refresh_token` out of HA log text before printing it.

HA writes the Google Cast system user's `refresh_token` in plaintext whenever a cast fails in
`_handle_signal_show_view`. The record reaches HA's own `system_log` and `/api/error_log`, which
`probe.py ha get error_log` prints verbatim. The Alloy stage in `k8s/roles/loki-homelab` keeps new
records out of Loki; this seam keeps the token out of THIS tool's stdout, including for the records
Loki already holds until its 744h retention expires.

Every rule is a `..._is_redacted` / `..._is_printed` pair, so a rule that silently stopped matching
and one that started eating the whole record both fail their own test. What must survive is the
`_handle_signal_show_view` marker: `docs/platform.md` tells the operator to query for it, and it is
the only query that catches a cast timed out on a worker thread.

The last test patches three names, which the monkeypatch ratchet caps at 0, so this module
carries an entry in `tests/repo/monkeypatch_allowlist.txt`. The seam those patches need belongs in
`probe_lib/ha.py`. Add it there, then drop the entry.
"""

import argparse

import pytest
from hypothesis import given
from hypothesis import strategies as st

from diagnostics.probe_lib import core
from lib import estate
from diagnostics.probe_lib import ha
from diagnostics.probe_lib import metrics
from lib.json_types import JsonObject

# The real token's shape (64 hex chars), with no entropy for gitleaks to read as a credential.
TOKEN = "f" * 64

RECORD = (
    "2026-09-29 14:24:06.552 ERROR (SyncWorker_23) [homeassistant.util.logging] Exception in "
    "_handle_signal_show_view when dispatching 'cast_show_view': "
    "({'hass_url': 'https://home-assistant.example', 'hass_uuid': 'abc', 'client_id': None, "
    f"'refresh_token': '{TOKEN}'}}, ChromecastInfo(...), 'lovelace', 0)"
)


def test_the_json_spelling_is_redacted():
    out = core.redact_log_secrets(f'{{"refresh_token": "{TOKEN}"}}')
    assert TOKEN not in out
    assert '"refresh_token": "<redacted>"' in out


def test_a_null_refresh_token_is_printed():
    """`None` is not a secret, and rewriting it would hide a real diagnostic."""
    line = "cast failed: {'client_id': None, 'refresh_token': None}"
    assert core.redact_log_secrets(line) == line


def test_ha_get_routes_its_body_through_the_redaction(monkeypatch, capsys):
    """The wiring, not the regex: `ha get error_log` must not print the raw body."""
    monkeypatch.setattr(estate, "domain", lambda: "example.test")
    monkeypatch.setattr(ha, "ha_token", lambda: "t")
    monkeypatch.setattr(ha, "ha_get", lambda url, token, resolve=None: RECORD)
    ns = argparse.Namespace(ha_cmd="get", path="error_log", dry_run=False)
    assert ha.run_ha(ns) == 0
    out = capsys.readouterr().out
    assert TOKEN not in out
    assert "_handle_signal_show_view" in out


def test_format_loki_routes_its_lines_through_the_redaction():
    """A `|= "_handle_signal_show_view"` query over records shipped before the Alloy stage."""
    data: JsonObject = {
        "data": {"result": [{"values": [["1759000000000000000", RECORD]]}]}
    }
    out = metrics.format_loki(data)
    assert TOKEN not in out
    assert "_handle_signal_show_view" in out


def test_raw_json_log_body_is_clean_past_the_key():
    # `loki-query --json` filters the raw body: the redaction must stop at the string's end.
    body = '["1", "GET /download?apikey=abc123"], ["2", "next line"]'
    assert core.redact_log_secrets(body) == (
        '["1", "GET /download?apikey=<redacted>"], ["2", "next line"]'
    )


DISCORD_TOKEN = "x" * 68
HA_WEBHOOK_ID = "f" * 64
AUTH_SECRET = "A" * 43 + "="


@pytest.mark.parametrize(
    ("line", "secret", "kept"),
    [
        (
            "POST https://discord.com/api/webhooks/1556410786111426693/"
            f"{DISCORD_TOKEN}/slack giving up after 1 attempt(s)",
            DISCORD_TOKEN,
            "webhooks/1556410786111426693/<redacted>/slack giving up",
        ),
        (
            f'{{"RequestPath":"/api/webhook/{HA_WEBHOOK_ID}","RouterName":"ha"}}',
            HA_WEBHOOK_ID,
            '"/api/webhook/<redacted>","RouterName":"ha"',
        ),
        (
            f"Generated new AUTH_SECRET: {AUTH_SECRET}",
            AUTH_SECRET,
            "Generated new AUTH_SECRET: <redacted>",
        ),
        (
            f'["1", "AUTH_SECRET already exists: {AUTH_SECRET}"], ["2", "next"]',
            AUTH_SECRET,
            'AUTH_SECRET already exists: <redacted>"], ["2", "next"]',
        ),
    ],
    ids=["discord-token", "ha-webhook-id", "peanut-generated", "peanut-set-raw-json"],
)
def test_pod_log_token_is_redacted_and_the_line_kept(line, secret, kept):
    out = core.redact_log_secrets(line)
    assert secret not in out
    assert kept in out


def test_subsonic_credentials_under_rest_are_redacted():
    out = core.redact_log_secrets(
        '"RequestPath":"/rest/ping?u=alice&p=pw&t=tok&s=salt&c=app"'
    )
    assert out == (
        '"RequestPath":"/rest/ping?u=<redacted>&p=<redacted>&t=<redacted>&s=<redacted>&c=app"'
    )


def test_json_escaped_ampersand_before_a_subsonic_param_is_redacted():
    out = core.redact_log_secrets(
        '"RequestPath":"/rest/ping?u=alice\\u0026p=pw\\u0026c=app"'
    )
    assert (
        out == '"RequestPath":"/rest/ping?u=<redacted>\\u0026p=<redacted>\\u0026c=app"'
    )


@pytest.mark.parametrize(
    "path",
    ["/api/items?p=2", "/api/rest/items?p=2&s=10", "/api/items", "/api/items?encode=1"],
)
def test_a_path_with_no_credential_param_is_printed(path):
    line = f'"RequestPath":"{path}"'
    assert core.redact_log_secrets(line) == line


SENTINEL = "SEKRIT0value"


@st.composite
def _spelled(draw, names):
    """A query parameter name as a client may spell it: any case, `_`/`-` inside, percent-encoded."""
    name = draw(st.sampled_from(names))
    chars = []
    for char in name:
        char = char.upper() if draw(st.booleans()) else char
        chars.append(f"%{ord(char):02X}" if draw(st.integers(0, 4)) == 0 else char)
        chars.append(draw(st.sampled_from(("", "", "", "_", "-", "%5F", "%2D"))))
    return "".join(chars)


@st.composite
def _logged(draw, names):
    """A log line carrying `?name=SENTINEL` behind any separator the redaction reads."""
    name = draw(_spelled(names))
    separator = draw(st.sampled_from(("?", "&", ";", "\\u0026")))
    prefix = draw(
        st.sampled_from(
            (
                "GET /api/x",
                '"RequestPath":"/x',
                "url=https://h/p?a=1",
                "/login?next=/cb",
            )
        )
    )
    suffix = draw(st.sampled_from(("", "&page=2", '"', " HTTP/1.1")))
    return f"{prefix}{separator}{name}={SENTINEL}{suffix}"


_SECRET_NAMES = sorted(set(core.SECRET_NAME_PARTS) | {"key", "rsskey", "pass", "code"})


@given(_logged(_SECRET_NAMES))
def test_a_credential_value_is_redacted_however_its_name_is_spelled(line):
    assert SENTINEL not in core.redact_log_secrets(line), line


@given(_logged(("page", "sort", "limit", "q")))
def test_a_value_behind_an_ordinary_name_is_printed_however_it_is_spelled(line):
    assert core.redact_log_secrets(line) == line

"""The Alloy config must redact the credentials that pods print into their own logs.

- Flux's notification-controller logs the full Discord webhook URL, token included, when a post
  fails. The token lets its holder post to the alert channel.
- Traefik's access lines carry Home Assistant's `/api/webhook/<id>` path. A mobile_app
  registration's id authenticates the companion app.
- PeaNUT prints its session-signing `AUTH_SECRET` at every start, whether it generated the
  secret or read it from the environment.
- The *arr apps log a failed Torznab call with its full URL, which holds Prowlarr's `apikey=`.
- Home Assistant prints the Google Cast user's `refresh_token` when a cast fails. The rest of
  that record must survive, because `|= "_handle_signal_show_view"` is the one query that finds
  the failure.

Loki is reachable from the LAN with no Authelia in front of it, so each value would sit in a 744h
store anyone on the LAN can query. Each test checks both halves: the value is gone, and the rest
of the line that diagnoses the failure is kept.
"""

import pytest

from _alloy_pods_pipeline import ship

# Real shapes and lengths, with no entropy for gitleaks to read as credentials.
DISCORD_TOKEN = "x" * 68
HA_WEBHOOK_ID = "f" * 64
AUTH_SECRET = "A" * 43 + "="
CAST_TOKEN = "f" * 64

DISCORD_LINE = (
    '{"level":"error","msg":"failed to send notification","error":"postMessage failed: failed to '
    "execute request: POST https://discord.com/api/webhooks/1556410786111426693/"
    f'{DISCORD_TOKEN}/slack giving up after 1 attempt(s): context deadline exceeded"}}'
)


@pytest.mark.parametrize(
    ("container", "namespace"),
    [("manager", "flux-system"), ("alertmanager", "observability")],
)
def test_the_discord_webhook_token_is_redacted_in_any_container(
    container: str, namespace: str
) -> None:
    out = ship(container, DISCORD_LINE, namespace=namespace)
    assert DISCORD_TOKEN not in out
    assert "api/webhooks/1556410786111426693/<redacted>/slack" in out
    assert "context deadline exceeded" in out


def test_the_ha_webhook_id_is_redacted_from_traefik_access_lines() -> None:
    line = (
        '{"ClientHost":"10.0.0.5","DownstreamStatus":500,"RequestHost":'
        f'"home-assistant.example","RequestMethod":"POST","RequestPath":"/api/webhook/{HA_WEBHOOK_ID}"'
        ',"RouterName":"home-assistant@kubernetescrd"}'
    )
    out = ship("access-log-rotate", line)
    assert HA_WEBHOOK_ID not in out
    assert '"RequestPath":"/api/webhook/<redacted>"' in out
    assert '"DownstreamStatus":500' in out


@pytest.mark.parametrize(
    "prefix", ["Generated new AUTH_SECRET: ", "AUTH_SECRET already exists: "]
)
def test_peanut_auth_secret_is_redacted_whether_generated_or_set(prefix: str) -> None:
    out = ship("peanut", prefix + AUTH_SECRET)
    assert AUTH_SECRET not in out
    assert out == prefix + "<redacted>"


@pytest.mark.parametrize(
    ("app", "key"),
    [
        ("sonarr", "f" * 32),
        ("radarr", "f" * 32),
        ("prowlarr", "f" * 32),
        ("sonarr", "F" * 32),
    ],
)
def test_the_torznab_apikey_is_redacted(app: str, key: str) -> None:
    out = ship(
        app,
        "[Warn] Torznab: Tokyo Toshokan (Prowlarr) server is currently unavailable. "
        f"http://prowlarr:9696/21/api?t=search&extended=1&apikey={key}&offset=0&limit=100",
    )
    assert key not in out
    assert "apikey=<redacted>" in out


def test_the_ha_cast_token_is_redacted_and_the_record_is_kept() -> None:
    record = (
        "Exception in _handle_signal_show_view when dispatching 'cast_show_view': "
        "({'hass_url': 'https://home-assistant.example', 'client_id': None, "
        f"'refresh_token': '{CAST_TOKEN}'}}, ChromecastInfo(...), 'lovelace', 0)"
    )
    out = ship("home-assistant", record)
    assert CAST_TOKEN not in out
    assert "<redacted>" in out
    assert "_handle_signal_show_view" in out and "hass_url" in out

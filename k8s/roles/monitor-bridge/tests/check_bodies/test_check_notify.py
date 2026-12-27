"""Getting a verdict out: Discord, the SMTP backstop, and what a fetch failure says.

The backstop exists because Discord is a single point of failure for alerting, and the throttle
exists because the backstop is not. A message that says the wrong thing about why a fetch failed
is its own defect — an operator reading "down" for what was really "unreachable" chases the
wrong system.
"""

import io
import urllib.error

from dataclasses import replace

import pytest

import bridge.config
import bridge.net
import bridge.parsing
import checks.notify
import email.message

from _fake_sources import FakeSources
from bridge.streaks import StampedCache


def _http_error(url, status, msg):
    """An HTTPError as a consumer sees it once bridge.net has read and closed the body.

    These fakes bypass _get_json, which is what closes a real response, and an HTTPError
    left open is a ResourceWarning at GC that filterwarnings=error fails some later test on.
    """
    err = urllib.error.HTTPError(url, status, msg, email.message.Message(), None)
    err.close()
    return err


def _discord_cycle(cfg, state, status=200, raises=None, url=None):
    cfg = replace(
        cfg, DISCORD_WEBHOOK_URL=url or "https://discord.com/api/webhooks/1/abc"
    )

    def get_json(*a, **k):
        if raises is not None:
            raise raises
        if status != 200:
            raise _http_error("u", status, "err")
        return {"name": "Homelab Alerts"}

    return checks.notify.check_discord(cfg, FakeSources(state=state, get_json=get_json))


def test_discord_two_consecutive_failures_alert(cfg, state):
    # The 2nd straight failure is a genuinely dead webhook -> down.
    assert _discord_cycle(cfg, state, status=404)[0]
    result = _discord_cycle(cfg, state, status=404)
    ok, msg = result
    assert not ok
    assert "404" in msg
    assert result.details == ("Alertmanager",)


def test_discord_valid_read_resets_streak(cfg, state):
    assert _discord_cycle(cfg, state, status=404)[0]  # streak 1
    ok, msg = _discord_cycle(cfg, state, status=200)  # webhook recovered
    assert ok
    assert "valid" in msg
    ok, msg = _discord_cycle(cfg, state, status=404)  # new streak, suppressed again
    assert ok
    assert "1/2" in msg


def test_discord_unreachable_rides_grace(cfg, state):
    ok, msg = _discord_cycle(cfg, state, raises=OSError("dns fail"))
    assert ok
    assert "1/2" in msg
    ok, msg = _discord_cycle(cfg, state, raises=OSError("dns fail"))
    assert not ok
    assert "dns fail" in msg


def test_discord_unreachable_redacts_the_webhook_url(cfg, state):
    # The reported vector: a webhook URL configured with no scheme. urllib raises
    # `ValueError: unknown url type: '<the whole URL>'`, and that URL is the channel's bearer
    # credential — it must not reach the check's msg (which check.py logs).
    url = "discord.com/api/webhooks/1/s3cr3t-token"
    _, msg = _discord_cycle(
        cfg,
        state,
        url=url,
        raises=ValueError("unknown url type: '%s'" % url),
    )
    assert "s3cr3t-token" not in msg
    assert url not in msg
    assert "redacted" in msg  # non-vacuous: the branch ran and said something
    assert "Alertmanager webhook" in msg  # and still names which channel failed


def test_discord_gitops_webhook_failure_pages(cfg):
    # A revoked GitOps/Renovate webhook (delivers rollback + Renovate digests, whose "alive"
    # marker greens regardless of delivery — no other alert covers it) pages, naming it, even
    # though the Alertmanager webhook is fine.
    cfg = replace(
        cfg,
        DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/1/alertmanager",
    )
    cfg = replace(
        cfg, DISCORD_GITOPS_WEBHOOK_URL="https://discord.com/api/webhooks/3/gitops"
    )

    def get(url, *a, **k):
        if "gitops" in url:
            raise _http_error(url, 404, "gone")
        return {"name": "Homelab Alerts"}

    src = FakeSources(get_json=get)
    assert checks.notify.check_discord(cfg, src)[0]  # streak 1, suppressed
    ok, msg = checks.notify.check_discord(cfg, src)  # streak 2, pages
    assert not ok
    assert "GitOps/Renovate" in msg and "404" in msg


def test_email_backstop_caches_success_within_interval(cfg):
    cfg = replace(cfg, SMTP_PASSWORD="app-pw", EMAIL_PROBE_INTERVAL_S=3600)
    cache: StampedCache = {"ts": 0.0, "ok": True, "msg": ""}
    calls = []

    def probe(_cfg):
        calls.append(1)
        return True, "SMTP login ok"

    # A stale ts probes; +1800 s is inside the interval and reads the cache; +3601 s re-probes.
    assert checks.notify.email_backstop(cfg, cache, now=10000.0, login=probe)[0]
    ok, msg = checks.notify.email_backstop(cfg, cache, now=11800.0, login=probe)
    assert ok and len(calls) == 1 and "verified" in msg
    checks.notify.email_backstop(cfg, cache, now=13601.0, login=probe)
    assert len(calls) == 2


def test_check_discord_email_backstop_failure_pages(cfg):
    # webhooks fine but the email 2nd channel's SMTP login fails -> Discord Delivery pages after streak
    cfg = replace(
        cfg,
        DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/1/alertmanager",
        DISCORD_GITOPS_WEBHOOK_URL="",
        SMTP_PASSWORD="app-pw",
    )
    src = FakeSources(get_json=lambda *a, **k: {"name": "Homelab Alerts"})

    def boom(_cfg):
        raise RuntimeError("auth refused")

    assert checks.notify.check_discord(cfg, src, smtp_login=boom)[0]  # streak 1, held
    ok, msg = checks.notify.check_discord(cfg, src, smtp_login=boom)  # streak 2, pages
    assert not ok
    assert "email backstop" in msg
    assert "auth refused" in msg


# What a fetch failure's message must carry, and what it must never carry.


def test_endpoint_label_omits_query_and_userinfo():
    assert "key" not in bridge.parsing.endpoint_label("http://h:1/p?api_key=key")
    assert bridge.parsing.endpoint_label("http://user:pw@h:1/p") == "h:1"


def test_get_json_attaches_the_error_body_to_httperror():
    """The cap string only ever reaches an operator if the body is read off HTTPError.

    urllib exposes it as a one-shot file object that nothing reads by default, so the
    server's own explanation is discarded and the alert says only "HTTP Error 403".
    """

    body = b'{"error":"AccessDenied: Transaction cap exceeded, see Caps & Alerts"}'

    def boom(*_a, **_k):
        raise urllib.error.HTTPError(
            "http://kopia:51515/api/v1/sources",
            403,
            "Forbidden",
            email.message.Message(),
            io.BytesIO(body),
        )

    with pytest.raises(urllib.error.HTTPError) as ei:
        bridge.net._get_json("http://kopia:51515/api/v1/sources", opener=boom)
    # Same type, and .code intact: check_discord branches on it to tell a revoked webhook
    # (decisive 404) from a transient network blip.
    assert ei.value.code == 403
    assert "kopia:51515" in str(ei.value)
    assert "Transaction cap exceeded" in str(ei.value)


def test_get_json_wraps_non_http_errors_without_leaking_the_url():
    def boom(*_a, **_k):
        raise TimeoutError("timed out")

    url = "https://discord.com/api/webhooks/123/s3cr3t-token"
    with pytest.raises(RuntimeError) as ei:
        bridge.net._get_json(url, opener=boom)
    assert "discord.com: timed out" == str(ei.value)
    assert "s3cr3t" not in str(ei.value)

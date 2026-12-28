"""Notification-path checks for monitor-bridge — webhook delivery, the SMTP backstop, long mutes.

Reads config as `cfg.X`, every query through the `src` argument
(`bridge.sources.Sources`) and its streak counters as `src.state` (`bridge.streaks.State`), so a
test hands in a fake `src` and gets zeroed streaks with it; `discord_webhook_ok` is from-imported and patched on THIS module, where it is bound.
`email_backstop` takes its cache as an argument, `src.state.email_probe` in production, and the
SMTP login as `login`, so a test hands in a stub rather than patching `_smtp_login_ok`.
Rule and enforcement: bridge/config.py's header.
"""

from collections.abc import Callable
import smtplib
import ssl
import time
import urllib.error

from bridge.config import Config
from bridge.sources import Sources
import bridge.streaks
from bridge.streaks import StampedCache
from bridge.common import HTTP_TIMEOUT
from bridge.types import CheckResult, as_object
from verdicts.notify import discord_webhook_ok


def _discord_webhooks(cfg: Config) -> list[tuple[str, str]]:
    """(label, url) pairs for each configured Discord webhook to verify (skips empties).

    The Alertmanager webhook is Alertmanager's `discord` receiver, the delivery hop for every
    alert; GitOps/Renovate's carries the
    gitops-deploy rollback alert AND the Renovate agent's digests (whose "alive" marker greens
    regardless of delivery). No other check reads either, so both are verified together.
    """
    return [
        (label, url)
        for label, url in (
            ("Alertmanager", cfg.DISCORD_WEBHOOK_URL),
            ("GitOps/Renovate", cfg.DISCORD_GITOPS_WEBHOOK_URL),
        )
        if url
    ]


# Hours muted out of the last 24. A mute that is ended and made again still counts, up to an hour
# of gaps. The lower bound tells one mute from the next.
LONG_MUTE_HOURS = 23
MUTE_OVER_HOURS = 12
MUTED_HOURS = (
    '24 * avg_over_time((max(alertmanager_silences{state="active"}) > bool 0)[24h:5m])'
)


def _redact(text: str, secrets: list[str]) -> str:
    """Replace every configured webhook URL found in `text` with a placeholder.

    A Discord webhook URL IS the bearer credential for that channel — anyone holding it can post
    to it — so it must never reach an alert message or the pod log. An exception raised while
    fetching one can quote it back verbatim: a URL configured with no scheme makes
    `urllib.request.Request` raise `ValueError: unknown url type: '<the whole URL>'`, and
    formatting that straight into the msg would reach check.py's log.

    Both forms of every configured URL are redacted — as configured, and with the scheme
    stripped — because urllib quotes the scheme-less remainder in some of its own errors. Every
    configured webhook is redacted, not just the one being fetched, so an error quoting a
    sibling channel's URL is covered too.
    """
    for secret in secrets:
        if not secret:
            continue
        for form in (secret, secret.split("://", 1)[-1]):
            if form:
                text = text.replace(form, "<redacted webhook URL>")
    return text


def _smtp_login_ok(cfg: Config) -> tuple[bool, str]:
    """Connect to the SMTP server over implicit TLS and AUTH with the notify creds. (ok, msg).

    A revoked/expired Gmail app-password fails at login; a broken SMTP endpoint fails at connect. NOOP
    then QUIT — never sends a message. Raises are caught by the caller and ridden through the streak.
    """
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(
        cfg.SMTP_HOST, cfg.SMTP_PORT, timeout=HTTP_TIMEOUT, context=ctx
    ) as s:
        s.login(cfg.SMTP_USER, cfg.SMTP_PASSWORD)
        s.noop()
    return True, "SMTP login ok (%s)" % cfg.SMTP_USER


def email_backstop(
    cfg: Config,
    probe: StampedCache,
    now: float | None = None,
    login: Callable[[Config], tuple[bool, str]] = _smtp_login_ok,
) -> tuple[bool, str]:
    """Throttled deliverability probe for the alert-email 2nd channel. (ok, msg).

    Empty SMTP_PASSWORD -> disabled (stays up). A SUCCESS is cached for EMAIL_PROBE_INTERVAL_S (so
    Gmail doesn't see an AUTH every cycle); a FAILURE isn't cached, so it re-probes every cycle until
    it recovers — and check_discord's DISCORD_CONSECUTIVE streak rides out a transient blip before
    paging. `probe` is the cache, `src.state.email_probe` in production, reset on container restart
    like the streak counters — no persistent state needed. `login` performs the SMTP login and
    returns (ok, msg) or raises; `_smtp_login_ok` in production.
    """
    if not cfg.SMTP_PASSWORD:
        return True, "email backstop disabled (no SMTP password)"
    now = now if now is not None else time.time()
    if probe["ok"] and now - probe["ts"] < cfg.EMAIL_PROBE_INTERVAL_S:
        return True, "email backstop ok (verified %.1fh ago)" % (
            (now - probe["ts"]) / 3600
        )
    try:
        ok, msg = login(cfg)
    except (
        Exception
    ) as e:  # revoked password / SMTP unreachable -> ride the check_discord streak
        ok, msg = False, "email backstop SMTP login FAILED: %s" % e
    if ok:
        probe["ts"] = now
    probe["ok"] = ok
    probe["msg"] = msg
    return ok, msg


def check_discord(
    cfg: Config,
    src: Sources,
    smtp_login: Callable[[Config], tuple[bool, str]] = _smtp_login_ok,
) -> tuple[bool, str]:
    """GET-verify EVERY configured Discord notification webhook still delivers, plus the email backstop.

    Verifies each webhook `_discord_webhooks` lists, Alertmanager's own among them. `down` if ANY is invalid, naming which. Each
    empty URL is skipped; all empty -> disabled (stays up), like
    check_n8n. Also probes the alert-email 2nd channel (email_backstop) — the independent delivery
    path this same monitor relies on when its Discord webhook is dead — so a silently revoked SMTP
    credential surfaces here too. Streak hysteresis (DISCORD_CONSECUTIVE, like check_ha_heartbeat):
    this check reaches the public internet (webhooks + SMTP), so a single transient non-200 / network
    blip pushes `up` with a streak msg and only the Nth straight failure pages — a genuinely dead
    webhook or SMTP credential stays bad and pages. `smtp_login` is the email backstop's login,
    passed to `email_backstop`; the registry calls this with `(cfg, src)` alone.
    """
    webhooks = _discord_webhooks(cfg)
    if not webhooks:
        return True, "Discord webhook check disabled (no URL)"
    ok, msg, valid, failed = True, "", [], ""
    for label, url in webhooks:
        try:
            data = src.get_json(url)
            name = as_object(data or {}, "discord webhook").get("name")
            w_ok, w_msg = discord_webhook_ok(
                200, name if isinstance(name, str) else None
            )
        except urllib.error.HTTPError as e:
            w_ok, w_msg = discord_webhook_ok(e.code)
        except (
            Exception
        ) as e:  # network/DNS blip -> ride the streak, don't page on one cycle
            # str(e) can quote the webhook URL, which is the channel's bearer credential, so it is
            # redacted; the real reason still reaches the operator.
            w_ok, w_msg = (
                False,
                "unreachable: %s" % _redact(str(e), [u for _, u in webhooks]),
            )
        if not w_ok:
            ok, msg, failed = False, "%s webhook: %s" % (label, w_msg), label
            break
        valid.append(label)
    if ok:
        e_ok, e_msg = email_backstop(cfg, src.state.email_probe, login=smtp_login)
        if e_ok:
            valid.append("email")
        else:
            ok, msg, failed = False, e_msg, "email backstop"
    if ok:
        src.state.down_streaks["discord"] = 0
        return True, "delivery channels valid (%s)" % ", ".join(valid)
    src.state.down_streaks["discord"], ok, msg = bridge.streaks.down_streak(
        src.state.down_streaks.get("discord", 0),
        cfg.DISCORD_CONSECUTIVE,
        msg,
        "transient grace",
    )
    return CheckResult(ok, msg, [failed])


def check_long_mute(cfg: Config, src: Sources) -> tuple[bool, str]:
    """Posts one line to Discord when a mute has been active for a day. (ok, msg).

    The line goes to the webhook itself and pings nobody. Down only when Discord refuses it, and
    the next cycle posts again.
    """
    if not cfg.DISCORD_WEBHOOK_URL:
        return True, "long-mute line disabled (no Discord webhook)"
    hours = src.prom_scalar(MUTED_HOURS)
    if hours is None:
        return True, "Alertmanager exports no silence count"
    msg = "alerts were muted for %.0f of the last 24 hours" % hours
    if hours < MUTE_OVER_HOURS:
        src.state.long_mute_posted = False
    if hours < LONG_MUTE_HOURS or src.state.long_mute_posted:
        return True, msg
    try:
        src.post_json(
            cfg.DISCORD_WEBHOOK_URL + "?wait=true",
            {
                "content": "alertmanager: %s. Karma lists each mute and who made it."
                % msg,
                "allowed_mentions": {"parse": []},
            },
        )
    except Exception as e:
        return False, _redact(
            "Discord refused the long-mute line: %s" % e, [cfg.DISCORD_WEBHOOK_URL]
        )
    src.state.long_mute_posted = True
    return True, msg

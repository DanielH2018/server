"""Pure parsing and string helpers for monitor-bridge — no I/O, no config, no state.

`FETCH_BODY_MAX` caps the error text `bridge/net.py` and `checks/r2.py` quote in a message.
"""

import urllib.parse

FETCH_BODY_MAX = 180


def parse_duration(s: str) -> float:
    """Parse a Prometheus-style duration ('900s', '15m', '1h', '2d') to seconds (float).

    A bare number is treated as seconds. The n8n check evaluates its failure window in
    Python (unlike the *_WINDOW vars that are interpolated straight into PromQL, which
    Prometheus parses), so it needs this.
    """
    s = str(s).strip()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if s and s[-1] in units:
        return float(s[:-1]) * units[s[-1]]
    return float(s)


def endpoint_label(url: str) -> str:
    """host:port for `url` — deliberately NOT the path or query.

    This ends up in check messages, which the pod log and Loki keep. `_get_json` is used for the
    Discord webhook probe, whose URL carries the webhook token IN THE PATH, so including
    the path would publish that token to the very channel it authenticates. Some *arr
    callers put keys in headers rather than the URL, but host:port is enough to name the
    service either way, which is the whole point.
    """
    netloc = urllib.parse.urlsplit(url).netloc
    return netloc.rsplit("@", 1)[-1] or "unknown host"


def describe_fetch_failure(url: str, exc: object) -> str:
    """Compose the message an unreachable or erroring HTTP source should page with.

    `_evaluate` otherwise renders a bare `str(exc)`, which for the common failures is close
    to content-free: a socket timeout stringifies to just "timed out", naming neither the
    endpoint nor the service. The 2026-08-02 B2 transaction-cap outage paged for 13h as
    `backup check error: timed out` — indistinguishable from a Kopia hiccup, while the real
    cause ("Transaction cap exceeded") sat in Kopia's own log.
    """
    return "%s: %s" % (endpoint_label(url), exc)

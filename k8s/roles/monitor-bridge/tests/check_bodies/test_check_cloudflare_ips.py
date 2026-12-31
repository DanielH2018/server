"""The cloudflare_ips allowlist against Cloudflare's published ranges.

`cloudflare_ips_verdict` is pure and decides drift, a match, or an implausibly short page.
`cloudflare_ips_drift` caches a success for a day and re-probes after any failure, so a red
tile clears one cycle after the list is fixed instead of at the next day's slot. The fetch and the cache are
parameters of the check, so nothing here patches the module.
"""

from dataclasses import replace
from email.message import Message
import urllib.error

from bridge.types import CheckResult
import checks.cloudflare_ips as cf
from _fake_sources import FakeSources
from bridge.streaks import ProbeCache

V4 = [f"198.51.{i}.0/24" for i in range(8)]
V6 = [f"2001:db8:{i:x}::/48" for i in range(4)]
PUBLISHED = V4 + V6


def _armed(cfg, expected=None):
    return replace(cfg, CLOUDFLARE_IPS_EXPECTED=frozenset(expected or PUBLISHED))


def _fresh_probe() -> ProbeCache:
    return {"ts": None, "ok": True, "msg": ""}


def _canned(ranges, calls):
    def fetch():
        calls.append(1)
        return list(ranges)

    return fetch


def test_a_range_cloudflare_added_is_drift_naming_it():
    result = CheckResult.of(
        cf.cloudflare_ips_verdict(PUBLISHED + ["203.0.113.0/24"], frozenset(PUBLISHED))
    )
    ok, msg = result
    assert not ok
    assert result.details == ("added 203.0.113.0/24",)
    assert "added:[203.0.113.0/24]" in msg
    assert "stale:[]" in msg


def test_a_range_cloudflare_dropped_is_drift_naming_it():
    ok, msg = cf.cloudflare_ips_verdict(PUBLISHED[1:], frozenset(PUBLISHED))
    assert not ok
    assert f"stale:[{PUBLISHED[0]}]" in msg


def test_a_failure_reprobes_next_cycle_and_clears_on_the_fix(cfg):
    # The sticky-DOWN case this check exists to shorten: drift pushes down, and the next cycle
    # after the allowlist is fixed pushes up, with no day-long wait in between.
    cfg = _armed(cfg)
    calls: list[int] = []
    probe = _fresh_probe()
    fetch = _canned(PUBLISHED + ["203.0.113.0/24"], calls)
    assert not cf.cloudflare_ips_drift(cfg, now=1000.0, fetch=fetch, probe=probe)[0]
    assert not cf.cloudflare_ips_drift(cfg, now=1300.0, fetch=fetch, probe=probe)[0]
    assert len(calls) == 2
    fixed = _armed(cfg, PUBLISHED + ["203.0.113.0/24"])
    assert cf.cloudflare_ips_drift(fixed, now=1600.0, fetch=fetch, probe=probe)[0]


def test_a_fetch_that_does_not_answer_is_down_and_not_cached(cfg):
    cfg = _armed(cfg)
    calls: list[int] = []
    probe = _fresh_probe()

    def boom():
        calls.append(1)
        raise RuntimeError("ips-v6: timed out")

    ok, msg = cf.cloudflare_ips_drift(cfg, now=1000.0, fetch=boom, probe=probe)
    assert not ok and "unverified" in msg and "ips-v6" in msg
    assert not cf.cloudflare_ips_drift(cfg, now=1300.0, fetch=boom, probe=probe)[0]
    assert len(calls) == 2


def test_an_http_error_from_a_range_page_is_a_failed_fetch(cfg):
    def refuse(url):
        err = urllib.error.HTTPError(url, 503, "unavailable", Message(), None)
        err.close()
        raise err

    cfg = replace(cfg, CLOUDFLARE_IPS_EXPECTED=frozenset({"192.0.2.0/24"}))
    result = CheckResult.of(
        cf.check_cloudflare_ips_drift(cfg, FakeSources(get_bytes=refuse))
    )
    assert not result.ok
    assert result.details == ("fetch failed",)

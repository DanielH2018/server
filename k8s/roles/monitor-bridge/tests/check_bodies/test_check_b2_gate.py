"""The B2-reachability gate: the throttled probe, and which failure holds the cache how long.

The B2 arm is self-contained: its own probe cache, its own two cache TTLs.

WHAT THIS ARM IS FOR: state-file checks report their last successful cron run rather than
current B2 health, so B2 can refuse every request while they read green. `b2_reachable` probes
B2 itself, and caches the outcome so
that watching a TRANSACTION cap does not spend it — but caches a transport failure for only
one cycle, because a connection that never landed was never billed.

Run: uv run pytest k8s/roles/monitor-bridge/tests/check_bodies/test_check_b2_gate.py
"""

import email.message
import urllib.error
from dataclasses import replace

import pytest

import checks.b2
from _fake_sources import FakeSources


def _arm_b2(cfg, key_id="kid", app_key="akey", interval=1800, transport_retry=300):
    return replace(
        cfg,
        B2_PROBE_KEY_ID=key_id,
        B2_PROBE_APPLICATION_KEY=app_key,
        B2_PROBE_INTERVAL_S=interval,
        B2_TRANSPORT_RETRY_S=transport_retry,
    )


_AUTH = {
    "accountId": "a1",
    "authorizationToken": "t",
    "apiInfo": {
        "storageApi": {
            "downloadUrl": "https://f000.example",
            "allowed": {"buckets": [{"id": "b1", "name": "bkt"}]},
        }
    },
}


def _http_error(url, code, msg):
    err = urllib.error.HTTPError(url, code, msg, email.message.Message(), None)
    # Closed, as _get_json leaves a real one: an open HTTPError is a ResourceWarning at GC,
    # which filterwarnings=error fails whichever test happens to be running then.
    err.close()
    return err


def _not_found(url, headers=None):
    raise _http_error(url, 404, 'download: {"code": "not_found", "status": 404}')


def _cap_denial(cfg):
    """The exception a real transaction-cap breach raises.

    _get_json re-raises urllib HTTPError UNTOUCHED (check.py, "Re-raise the SAME type") and wraps
    only non-HTTP failures as RuntimeError. b2_reachable branches on exactly that distinction
    to pick a cache TTL, so a test that fakes a 403 as a RuntimeError would exercise the transport
    path and prove the opposite of what it claims.
    """
    return _http_error(cfg.B2_PROBE_URL, 403, "Forbidden: transaction_cap_exceeded")


def test_b2_reachable_disabled_without_credentials(cfg):
    cfg = _arm_b2(cfg, key_id="", app_key="")
    ok, msg = checks.b2.check_b2_reachable(cfg, FakeSources(), now=10_000)
    assert ok is True and "disabled" in msg


@pytest.mark.parametrize(
    ("response", "ok", "must_contain"),
    [
        pytest.param(
            {**_AUTH, "authorizationToken": None},
            True,
            ("reachable",),
            id="ok_on_account_id",
        ),
        # Version-tolerant: Backblaze publishes a v4 body example (accountId top-level) but none
        # for v3, so either field proves it's B2. Pinning one shape would page every cycle if it
        # moved.
        pytest.param(
            {**_AUTH, "accountId": None},
            True,
            (),
            id="accepts_authorization_token_only",
        ),
        # A 200 from something that isn't B2 must not read as healthy.
        pytest.param(
            {"unexpected": 1}, False, ("accountId",), id="rejects_unrecognised_response"
        ),
    ],
)
def test_b2_authorize(response, ok, must_contain, cfg):
    cfg = replace(cfg, B2_PROBE_KEY_ID="kid", B2_PROBE_APPLICATION_KEY="akey")
    src = FakeSources(get_json=lambda url, headers=None: response, get_bytes=_not_found)
    result_ok, msg = checks.b2.b2_authorize(cfg, src)
    assert result_ok is ok
    for s in must_contain:
        assert s in msg


def test_b2_reachable_surfaces_the_cap_error_text(cfg):
    # G3: the alert must name the CAUSE. B2 answers a cap breach with transaction_cap_exceeded,
    # and _get_json appends the response body to the HTTPError, so it has to reach the message.
    cfg = _arm_b2(cfg)

    def _boom(url, headers=None):
        raise _cap_denial(cfg)

    src = FakeSources(get_json=_boom)
    ok, msg = checks.b2.check_b2_reachable(cfg, src, now=10_000)
    assert ok is False and "transaction_cap_exceeded" in msg


def test_b2_reachable_caches_failure_and_does_not_reprobe(cfg):
    # THE cost-critical property. The fault being detected is a transaction cap, so a failure must
    # NOT re-probe every cycle the way email_backstop does — that would spend the exhausted budget.
    cfg = _arm_b2(cfg)
    calls = []

    def _boom(url, headers=None):
        calls.append(url)
        raise _cap_denial(cfg)

    src = FakeSources(get_json=_boom)
    first_ok, _ = checks.b2.check_b2_reachable(cfg, src, now=10_000)
    # The first cycle here reads again to confirm the failure; the other four are inside the interval.
    for offset in (300, 600, 900, 1200, 1500):
        ok, msg = checks.b2.check_b2_reachable(cfg, src, now=10_000 + offset)
        assert ok is False
        assert (
            "transaction_cap_exceeded" in msg
        )  # cached verdict still reported every cycle
    assert first_ok is False
    assert len(calls) == 2, "a confirmed failure must not re-probe: %d calls" % len(
        calls
    )


def test_b2_reachable_reprobes_a_transport_failure_next_cycle(cfg):
    # The REJECT half of the caching pair above. A failure that never reached B2 was billed
    # nothing, so the cost argument that justifies the 30-minute cache does not apply to it, and
    # holding it would pin the gate DOWN after the outage ends, because the cache would hold back
    # the RECOVERY as well as the retry.
    cfg = _arm_b2(cfg, interval=1800, transport_retry=300)
    calls = []
    # _get_json wraps DNS/connect/timeout failures as RuntimeError; only these take the short TTL.
    outcomes = [RuntimeError("b2 api: Temporary failure in name resolution")]

    def _flaky(url, headers=None):
        calls.append(url)
        if outcomes:
            raise outcomes.pop(0)
        return _AUTH

    src = FakeSources(get_json=_flaky, get_bytes=_not_found)
    ok, msg = checks.b2.check_b2_reachable(cfg, src, now=10_000)
    assert ok is False and "name resolution" in msg
    # One cycle later the transport TTL has expired, so the gate re-probes and recovers — where a
    # cap denial would still be reporting its cached verdict for another 25 minutes.
    ok, msg = checks.b2.check_b2_reachable(cfg, src, now=10_300)
    assert ok is True, "a transport failure must re-probe next cycle, got: %s" % msg
    assert len(calls) == 2, "expected a re-probe, got %d calls" % len(calls)


def test_b2_transport_retry_is_shorter_than_the_probe_interval(cfg):
    # The two TTLs must not converge: if the transport retry ever reached B2_PROBE_INTERVAL_S the
    # split above would be a no-op that still reads as implemented.
    assert cfg.B2_TRANSPORT_RETRY_S < cfg.B2_PROBE_INTERVAL_S


def test_b2_reachable_reprobes_after_the_interval(cfg):
    cfg = _arm_b2(cfg, interval=1800)
    calls = []

    def _ok(url, headers=None):
        calls.append(url)
        return _AUTH

    src = FakeSources(get_json=_ok, get_bytes=_not_found)
    checks.b2.check_b2_reachable(cfg, src, now=10_000)
    checks.b2.check_b2_reachable(cfg, src, now=10_000 + 1799)  # still cached
    assert len(calls) == 1
    checks.b2.check_b2_reachable(cfg, src, now=10_000 + 1801)  # interval elapsed
    assert len(calls) == 2


def test_b2_reachable_reads_a_spent_class_b_cap_as_down(cfg):
    # Authorizing is a Class C call, and B2 caps Class B separately: a spent Class B cap leaves
    # authorize answering 200, so only the Class B call can see it.
    cfg = _arm_b2(cfg)

    def _class_b_capped(url, headers=None):
        raise _cap_denial(cfg)

    src = FakeSources(
        get_json=lambda url, headers=None: _AUTH, get_bytes=_class_b_capped
    )
    ok, msg = checks.b2.check_b2_reachable(cfg, src, now=10_000)
    assert ok is False
    assert "Class B probe" in msg and "transaction_cap_exceeded" in msg
    # Billed, so once confirmed it holds the full interval like a Class C denial.
    checks.b2.check_b2_reachable(cfg, src, now=10_000 + 300)
    checks.b2.check_b2_reachable(cfg, src, now=10_000 + 1500)
    assert src.queries("get_bytes") == 2 * [
        "https://f000.example/file/bkt/%s" % checks.b2.B2_CLASS_B_PROBE_FILE
    ]


def _bare_404(url, headers=None):
    raise _http_error(url, 404, "Not Found")


@pytest.mark.parametrize(
    ("auth", "download", "must_contain"),
    [
        pytest.param(
            {"accountId": "a1", "authorizationToken": "t"},
            _not_found,
            "downloadUrl",
            id="no_download_url_is_not_class_c_only",
        ),
        pytest.param(
            _AUTH,
            _bare_404,
            "Class B probe",
            id="a_404_without_not_found_is_not_b2",
        ),
        pytest.param(
            _AUTH,
            lambda url, headers=None: b"",
            "must not exist",
            id="the_probe_name_existing_is_down",
        ),
    ],
)
def test_b2_authorize_class_b_arm_is_flagged(auth, download, must_contain, cfg):
    cfg = replace(cfg, B2_PROBE_KEY_ID="kid", B2_PROBE_APPLICATION_KEY="akey")

    src = FakeSources(get_json=lambda url, headers=None: auth, get_bytes=download)
    try:
        ok, msg = checks.b2.b2_authorize(cfg, src)
    except urllib.error.HTTPError as e:
        ok, msg = False, str(e)
    assert ok is False and must_contain in msg

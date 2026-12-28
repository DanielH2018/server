"""Cloudflare R2 usage against the free tier.

`r2_classify_operations` splits the two billed classes and names any action it does not know,
because an unknown action counted as free is how a breach goes unseen. `check_r2_usage` caches a
success and reprobes after a failure, so an R2 outage cannot storm the API.
"""

from datetime import datetime, timezone

from dataclasses import replace

import pytest

import checks.r2
from _fake_sources import FakeSources
from bridge.types import CheckResult


# A fixed epoch, not the live clock: the verdict must not move with wall time.
R2_NOW = 1_780_000_000.0


def _ops(**counts):
    return [
        {"dimensions": {"actionType": a}, "sum": {"requests": n}}
        for a, n in counts.items()
    ]


def test_r2_month_start_is_utc_first_of_month():
    now = datetime(2026, 8, 15, 13, 47, 9, tzinfo=timezone.utc).timestamp()
    assert checks.r2.r2_month_start(now) == datetime(2026, 8, 1, tzinfo=timezone.utc)


def test_r2_classify_splits_the_two_billed_classes():
    billed = {"PutObject": 10, "UploadPart": 5, "GetObject": 100, "HeadObject": 7}
    free = {"DeleteObject": 1000, "AbortMultipartUpload": 50}
    assert checks.r2.r2_classify_operations(_ops(**billed, **free)) == (15, 107, [])


def test_r2_classify_counts_unknown_actions_as_class_a_and_names_them():
    # Over-counting the tighter arm is the safe direction, and the name explains the jump.
    a, b, unknown = checks.r2.r2_classify_operations(_ops(PutObject=1, SomeNewOp=42))
    assert (a, b) == (43, 0)
    assert unknown == ["SomeNewOp"]


# The free-tier limits checks/r2.py passes in from bridge/config.py's R2_* defaults. Written out
# here rather than read from cfg so the percentages asserted below are checkable by eye, and so a
# test that means to vary one limit says so with an override.
_FREE_TIER = {
    "storage_max_gb": 10,
    "class_a_max": 1_000_000,
    "class_b_max": 10_000_000,
    "uploads_max": 25,
    "max_pct": 80,
}


def _verdict(*args, **overrides):
    """r2_usage_verdict at the deployed free-tier limits, with any of them overridden."""
    return checks.r2.r2_usage_verdict(*args, **{**_FREE_TIER, **overrides})


def test_r2_verdict_down_on_class_b_breach_names_only_that_arm():
    result = _verdict(0, 0, 0, 9_000_000, [])
    ok, msg = result
    assert not ok
    assert result.details == ("Class B",)
    assert "Class B at 90%" in msg
    assert "storage at" not in msg


def test_r2_verdict_breaches_at_exactly_the_threshold():
    ok, _ = _verdict(8_000_000_000, 0, 0, 0, [])
    assert not ok


def test_r2_verdict_down_on_orphaned_multipart_uploads():
    # The quiet storage fill: these bill as bytes and never appear in an object listing.
    ok, msg = _verdict(0, 500, 0, 0, [])
    assert not ok
    assert "500 incomplete multipart uploads" in msg
    assert "AbortIncompleteMultipartUpload" in msg


def _r2_payload(storage=None, operations=None) -> dict:
    account = {
        "storage": storage if storage is not None else [],
        "operations": operations or [],
    }
    return {"data": {"viewer": {"accounts": [account]}}}


def test_r2_query_parses_storage_and_operations(cfg):
    payload = _r2_payload(
        storage=[{"max": {"payloadSize": 900, "metadataSize": 100, "uploadCount": 3}}],
        operations=_ops(PutObject=2, GetObject=8),
    )
    src = FakeSources(post_json=lambda *a, **k: payload)
    usage = checks.r2.r2_query_usage(cfg, src, R2_NOW)
    assert usage.storage_bytes == 1000
    assert usage.uploads == 3
    assert (usage.class_a, usage.class_b) == (2, 8)
    assert usage.unknown_actions == []


def test_r2_query_raises_on_graphql_errors(cfg):
    # Data beside `errors` is partial, so it must not read as real usage.
    payload = _r2_payload(
        storage=[{"max": {"payloadSize": 900, "metadataSize": 100, "uploadCount": 3}}],
        operations=_ops(PutObject=2),
    )
    payload["errors"] = [{"message": "unauthorized"}]
    src = FakeSources(post_json=lambda *a, **k: payload)
    with pytest.raises(RuntimeError, match="unauthorized"):
        checks.r2.r2_query_usage(cfg, src, R2_NOW)


def test_r2_query_raises_when_no_account_matches(cfg):
    src = FakeSources(post_json=lambda *a, **k: {"data": {"viewer": {"accounts": []}}})
    with pytest.raises(RuntimeError, match="CF_ACCOUNT_ID"):
        checks.r2.r2_query_usage(cfg, src, R2_NOW)


def _arm_r2(cfg):
    return replace(
        cfg, CF_ACCOUNT_ID="acct", CF_ANALYTICS_TOKEN="tok", R2_BUCKET="bucket"
    )


def test_r2_usage_caches_a_success(cfg):
    cfg = _arm_r2(cfg)
    src = FakeSources(post_json=lambda *a, **k: _r2_payload())
    checks.r2.check_r2_usage(cfg, src, now=1000.0)
    ok, msg = checks.r2.check_r2_usage(
        cfg, src, now=1000.0 + cfg.R2_PROBE_INTERVAL_S - 1
    )
    assert ok
    assert len(src.queries("post_json")) == 1
    assert "checked" in msg


def test_r2_usage_reprobes_after_a_failure(cfg):
    # Unlike b2_reachable, a failure is NOT cached: these calls are free, so re-probing costs
    # nothing and finds recovery a cycle sooner.
    cfg = _arm_r2(cfg)
    over_storage = _r2_payload(storage=[{"max": {"payloadSize": 9_000_000_000}}])
    src = FakeSources(post_json=lambda *a, **k: over_storage)
    assert not checks.r2.check_r2_usage(cfg, src, now=1000.0)[0]
    assert not checks.r2.check_r2_usage(cfg, src, now=1001.0)[0]
    assert len(src.queries("post_json")) == 2


def _stored(payload_size):
    return _r2_payload(
        storage=[{"max": {"payloadSize": payload_size, "uploadCount": 30}}]
    )


@pytest.mark.parametrize(
    "gap",
    [_r2_payload(), _stored(None), _stored(0)],
    ids=["no row", "null", "zero"],
)
def test_r2_usage_keeps_the_last_storage_number_through_a_gap(cfg, gap):
    cfg = _arm_r2(cfg)
    answers = iter([_stored(9_000_000_000), gap])
    src = FakeSources(post_json=lambda *a, **k: next(answers))
    checks.r2.check_r2_usage(cfg, src, now=1000.0)
    ok, msg = checks.r2.check_r2_usage(cfg, src, now=1300.0)
    assert not ok
    assert "storage 9.00/10 GB (90%)" in msg
    assert "30 incomplete multipart uploads" in msg
    assert "showing the last one read" in msg


def test_r2_usage_goes_down_after_hours_without_a_storage_number(cfg):
    # A restart leaves no number to keep, so the first answers say so and stay up.
    cfg = _arm_r2(cfg)
    src = FakeSources(post_json=lambda *a, **k: _r2_payload())
    ok, msg = checks.r2.check_r2_usage(cfg, src, now=1000.0)
    assert ok
    assert "storage not read yet" in msg
    later = 1000.0 + cfg.R2_STORAGE_UNREAD_MAX_S
    result = CheckResult.of(checks.r2.check_r2_usage(cfg, src, now=later))
    assert not result[0]
    assert result.details == ("storage reading",)
    assert "no storage number for 6h" in result[1]

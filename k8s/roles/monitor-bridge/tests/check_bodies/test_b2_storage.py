"""B2 free-tier STORAGE headroom — the stored-bytes half of the B2 budget.

The live API call is not exercised here (it spends the transaction cap it guards); these cover the
pure summing and verdict logic, and `docs/archive/b2-transaction-cap-monitoring-gaps.md` carries the
operator smoke-test that proves B2 accepts the query.
"""

from dataclasses import replace

import pytest

from bridge.types import CheckResult
import checks.b2
from _fake_sources import FakeSources


def test_sum_versions_counts_every_version_including_hidden():
    """A hidden version bills as stored bytes and does NOT appear in a plain object listing —
    omitting it is one way this number reads lower than the invoice."""
    pages = [
        {
            "files": [
                {"contentLength": 0, "action": "hide"},
                {"contentLength": 2000, "action": "upload"},
            ]
        },
        {"files": [{"contentLength": 1000, "action": "upload"}]},
    ]
    usage = checks.b2.b2_sum_versions(pages)
    assert (usage.total_bytes, usage.versions) == (3000, 3)


def test_verdict_treats_a_truncated_walk_as_failure():
    """Under-reporting is the dangerous direction.

    A partial sum looks like headroom we do not have, so a truncated listing must page rather than
    report a smaller number confidently.
    """
    usage = checks.b2.b2_sum_versions([{"files": [{"contentLength": 10**9}]}])
    ok, msg = checks.b2.b2_storage_verdict(
        usage, True, cap=10e9, max_pct=80, max_pages=50
    )
    assert not ok
    assert "FLOOR" in msg


@pytest.mark.parametrize("size", [1e9, 9e9], ids=["up", "over_threshold"])
def test_the_message_names_the_number_of_unfinished_uploads(b2_cfg, size):
    files = [
        {"action": "upload", "contentLength": size},
        {"action": "start", "contentLength": 0},
        {"action": "start", "contentLength": 0},
    ]
    src = _storage_src(lambda url, payload, headers=None: {"files": files})
    _, msg = checks.b2.check_b2_storage(b2_cfg, src, now=1000.0)
    assert "3 versions, 2 unfinished uploads not sized" in msg


def _v4_auth(*buckets):
    return {
        "authorizationToken": "tok",
        "apiInfo": {
            "storageApi": {
                "apiUrl": "https://api",
                "allowed": {"buckets": [{"id": b, "name": b} for b in buckets]},
            }
        },
    }


def test_a_key_scoped_to_several_buckets_names_no_bucket():
    assert checks.b2.b2_storage_api(_v4_auth("b1", "b2")) == (
        "https://api",
        "tok",
        None,
    )


# The pagination cursor
# `truncated` is set True ONLY by exhausting B2_STORAGE_MAX_PAGES, so ANY early stop, such as a
# renamed cursor field, returns (pages, False) and b2_storage_verdict reports a partial sum as a
# confident total.


def _paging_stub(pages):
    """Stub for Sources.post_json that replays `pages` and records each request payload."""
    sent = []
    it = iter(pages)

    def fake(url, payload, headers=None):
        sent.append(payload)
        return next(it)

    return fake, sent


@pytest.mark.parametrize(
    ("cursor", "start"),
    [
        pytest.param(
            {"nextFileName": "b.txt", "nextFileId": "4_zid"},
            {"startFileName": "b.txt", "startFileId": "4_zid"},
            id="name_and_id",
        ),
        # B2 can return a name with no id; needing both would end the walk early.
        pytest.param(
            {"nextFileName": "b.txt"}, {"startFileName": "b.txt"}, id="name_only"
        ),
    ],
)
def test_the_cursor_is_threaded_into_the_next_request(cfg, cursor, start):
    fake, sent = _paging_stub([{"files": [], **cursor}, {"files": []}])
    src = FakeSources(post_json=fake)
    pages, truncated = checks.b2.b2_list_versions(cfg, src, "https://api", "tok", "bkt")
    assert len(pages) == 2
    assert truncated is False
    assert {k: v for k, v in sent[1].items() if k.startswith("startFile")} == start


def test_a_cursor_that_never_clears_reports_truncated(cfg):
    """The page cap must fail LOUD rather than silently under-counting — b2_storage_verdict keys
    on this flag to refuse a verdict it cannot stand behind."""
    fake, _ = _paging_stub(
        [{"files": [], "nextFileName": "n", "nextFileId": "i"}]
        * cfg.B2_STORAGE_MAX_PAGES
    )
    src = FakeSources(post_json=fake)
    pages, truncated = checks.b2.b2_list_versions(cfg, src, "https://api", "tok", "bkt")
    assert len(pages) == cfg.B2_STORAGE_MAX_PAGES
    assert truncated is True


# How long a verdict holds: an up listing a day, a confirmed down one an hour, a failed one not at all.


@pytest.fixture
def b2_cfg(cfg):
    return replace(cfg, B2_PROBE_KEY_ID="kid", B2_PROBE_APPLICATION_KEY="key")


def _storage_src(post_json, state=None):
    return FakeSources(
        state=state,
        get_json=lambda url, headers=None: _v4_auth("b1"),
        post_json=post_json,
    )


def test_a_bucket_over_the_threshold_is_listed_once_an_hour(b2_cfg):
    src = _storage_src(
        lambda url, payload, headers=None: {"files": [{"contentLength": 9e9}]}
    )
    results = [
        checks.b2.check_b2_storage(b2_cfg, src, now=1000.0 + 300 * cycle)
        for cycle in range(36)
    ]
    assert len(src.queries("post_json")) == 4
    assert not any(ok for ok, _ in results)
    assert {CheckResult.of(r).details for r in results} == {("storage over 80%",)}
    assert "(checked" not in results[0][1]
    assert results[11][1].endswith("(checked 1h ago)")


def test_a_failed_listing_is_retried_on_the_next_cycle(b2_cfg):
    def refuse(url, payload, headers=None):
        raise RuntimeError("HTTP Error 503")

    first = _storage_src(refuse)
    failed = CheckResult.of(checks.b2.check_b2_storage(b2_cfg, first, now=1000.0))
    assert not failed.ok
    assert failed.details == ("probe failed",)

    second = _storage_src(
        lambda url, payload, headers=None: {"files": [{"contentLength": 1e9}]},
        state=first.state,
    )
    ok, msg = checks.b2.check_b2_storage(b2_cfg, second, now=1300.0)
    assert ok
    assert "(checked" not in msg


@pytest.mark.parametrize(
    ("entry", "ok", "details"),
    [
        ({"action": "upload"}, False, ("probe failed",)),
        ({"action": "hide", "contentLength": 0}, True, ()),
    ],
    ids=["no_length", "length_zero"],
)
def test_a_version_with_no_length_fails_the_probe_and_a_zero_does_not(
    b2_cfg, entry, ok, details
):
    src = _storage_src(lambda url, payload, headers=None: {"files": [entry]})
    result = CheckResult.of(checks.b2.check_b2_storage(b2_cfg, src, now=1000.0))
    assert (result.ok, result.details) == (ok, details)

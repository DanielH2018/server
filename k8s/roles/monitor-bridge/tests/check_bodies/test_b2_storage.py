"""B2 free-tier STORAGE headroom — the stored-bytes half of the B2 budget.

The live API call is not exercised here (it spends the transaction cap it guards); these cover the
pure summing and verdict logic, and `docs/archive/b2-transaction-cap-monitoring-gaps.md` carries the
operator smoke-test that proves B2 accepts the query.
"""

from dataclasses import replace

import pytest

from bridge.types import CheckResult
import checks.b2
import registry
from _fake_sources import FakeSources


def test_sum_versions_counts_every_version_including_hidden():
    """Hidden and unfinished versions bill as stored bytes and do NOT appear in a plain object
    listing — omitting them is the specific way this number reads lower than the invoice."""
    pages = [
        {"files": [{"contentLength": 1000}, {"contentLength": 2000, "action": "hide"}]},
        {"files": [{"contentLength": 3000, "action": "start"}]},
    ]
    total, count = checks.b2.b2_sum_versions(pages)
    assert total == 6000
    assert count == 3


def test_sum_versions_tolerates_the_size_field_and_missing_lengths():
    total, count = checks.b2.b2_sum_versions([{"files": [{"size": 500}, {}]}])
    assert total == 500
    assert count == 2


def test_verdict_ok_under_threshold():
    ok, msg = checks.b2.b2_storage_verdict(
        1e9, 10, False, cap=10e9, max_pct=80, max_pages=50
    )
    assert ok
    assert "10%" in msg


def test_verdict_down_over_threshold():
    result = CheckResult.of(
        checks.b2.b2_storage_verdict(9e9, 10, False, cap=10e9, max_pct=80, max_pages=50)
    )
    ok, msg = result
    assert not ok
    assert "90%" in msg
    assert result.details == ("storage over 80%",)


def test_verdict_treats_a_truncated_walk_as_failure():
    """Under-reporting is the dangerous direction.

    A partial sum looks like headroom we do not have, so a truncated listing must page rather than
    report a smaller number confidently.
    """
    ok, msg = checks.b2.b2_storage_verdict(
        1e9, 50000, True, cap=10e9, max_pct=80, max_pages=50
    )
    assert not ok
    assert "FLOOR" in msg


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


def test_storage_api_reads_the_one_bucket_of_a_v4_key():
    assert checks.b2.b2_storage_api(_v4_auth("b1")) == ("https://api", "tok", "b1")


def test_a_key_scoped_to_several_buckets_names_no_bucket():
    assert checks.b2.b2_storage_api(_v4_auth("b1", "b2")) == (
        "https://api",
        "tok",
        None,
    )


def test_storage_disabled_without_credentials(cfg):
    cfg = replace(cfg, B2_PROBE_KEY_ID="")
    ok, msg = checks.b2.check_b2_storage(cfg, FakeSources())
    assert ok
    assert "disabled" in msg


def test_storage_is_gated_by_b2_reachable():
    """A transaction cap fails both this and b2_reachable; one root cause must not light two
    monitors, which is precisely what the B2 gate is for."""
    gates = {c.name: c.gate for c in registry.build_checks()}
    assert gates["b2_storage"] == "b2_reachable"


# The pagination cursor
# b2_list_versions fails in the dangerous direction: `truncated` is set True ONLY by
# exhausting B2_STORAGE_MAX_PAGES, so ANY early stop — a renamed cursor field, a page carrying
# files but neither nextFileName nor nextFileId — returns (pages, False) and b2_storage_verdict
# reports a partial sum as a confident total. A bucket under the 1000 maxFileCount fits one page,
# which is the shape that breaks silently the first time the bucket crosses 1000. None of this
# needs a live call: the fake Sources answers post_json, zero B2 spend.


def _paging_stub(pages):
    """Stub for Sources.post_json that replays `pages` and records each request payload."""
    sent = []
    it = iter(pages)

    def fake(url, payload, headers=None):
        sent.append(payload)
        return next(it)

    return fake, sent


def test_the_cursor_is_threaded_into_the_next_request(cfg):
    fake, sent = _paging_stub(
        [
            {"files": [], "nextFileName": "b.txt", "nextFileId": "4_zid"},
            {"files": []},
        ]
    )
    src = FakeSources(post_json=fake)
    pages, truncated = checks.b2.b2_list_versions(cfg, src, "https://api", "tok", "bkt")
    assert len(pages) == 2
    assert truncated is False
    assert sent[1]["startFileName"] == "b.txt", "second request must carry nextFileName"
    assert sent[1]["startFileId"] == "4_zid", "second request must carry nextFileId"


def test_a_page_with_no_cursor_ends_the_walk(cfg):
    fake, sent = _paging_stub([{"files": [{"contentLength": 1}]}])
    src = FakeSources(post_json=fake)
    pages, truncated = checks.b2.b2_list_versions(cfg, src, "https://api", "tok", "bkt")
    assert len(pages) == 1
    assert truncated is False
    assert "startFileName" not in sent[0] and "startFileId" not in sent[0]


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


def test_a_name_only_cursor_still_paginates(cfg):
    """B2 can return nextFileName without nextFileId.

    Requiring both would end the walk early and under-count — the silent direction.
    """
    fake, sent = _paging_stub([{"files": [], "nextFileName": "b.txt"}, {"files": []}])
    src = FakeSources(post_json=fake)
    pages, truncated = checks.b2.b2_list_versions(cfg, src, "https://api", "tok", "bkt")
    assert len(pages) == 2
    assert truncated is False
    assert sent[1]["startFileName"] == "b.txt"
    assert "startFileId" not in sent[1]


# How long a verdict holds: an up listing a day, a down one an hour, a failed one not at all.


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
    assert len(src.queries("post_json")) == 3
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

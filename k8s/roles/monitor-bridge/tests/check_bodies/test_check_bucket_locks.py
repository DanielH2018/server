"""The R2 etcd lock row ADR-0041 adds."""

import calendar
import email.message
import io
import urllib.error
import urllib.parse
from dataclasses import replace
from datetime import date, timedelta

import pytest

import checks.r2
from _fake_sources import FakeSources
from bridge.sources import Sources
from verdicts.storage import R2_CANARY_PREFIX

TODAY = date(2026, 11, 23)
NOON = calendar.timegm((2026, 11, 23, 12, 0, 0))


def _canary(day: date) -> str:
    return R2_CANARY_PREFIX + day.isoformat()


class FakeR2:
    """A bucket whose lock refuses each delete or overwrite of a key in `locked`."""

    def __init__(self, keys: list[str], locked: set[str]):
        self.keys = list(keys)
        self.locked = locked
        self.puts: list[tuple[str, bytes | None]] = []

    def send(self, method, url, headers, body=None):
        assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=kid/")
        key = urllib.parse.urlsplit(url).path.removeprefix("/etcd-r2/")
        if method == "GET":
            return "".join("<Key>%s</Key>" % k for k in self.keys).encode()
        if key in self.locked and (method == "DELETE" or key in self.keys):
            raise _http_error(url, 409, "<Code>ObjectLockedByBucketPolicy</Code>")
        if method == "PUT":
            self.puts.append((key, body))
            self.keys.append(key)
            return b""
        self.keys.remove(key)
        return b""


def _http_error(url, code, msg):
    err = urllib.error.HTTPError(url, code, msg, email.message.Message(), None)
    err.close()
    return err


@pytest.fixture
def r2_cfg(cfg):
    return replace(
        cfg,
        CF_ACCOUNT_ID="acct",
        R2_BUCKET="etcd-r2",
        R2_S3_KEY_ID="kid",
        R2_S3_SECRET_KEY="secret",
    )


def _run(r2_cfg, bucket, now=NOON, state=None):
    src = FakeSources(state=state, send=bucket.send)
    return checks.r2.check_r2_etcd_lock(r2_cfg, src, now=now), src


def test_a_refused_delete_of_yesterdays_canary_is_clean(r2_cfg):
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Autonomous-role contract (the one row that writes)
    yesterday = _canary(TODAY - timedelta(days=1))
    bucket = FakeR2([yesterday], locked={yesterday, _canary(TODAY)})
    (ok, msg), _ = _run(r2_cfg, bucket)
    assert ok, msg
    assert bucket.puts == [(_canary(TODAY), b"")]


def test_a_canary_r2_deletes_inside_the_lock_is_flagged(r2_cfg):
    yesterday = _canary(TODAY - timedelta(days=1))
    result, _ = _run(r2_cfg, FakeR2([yesterday], locked=set()))
    assert not result.ok
    assert result.details == ("lock missing",)


def test_a_canary_past_the_lock_that_r2_refuses_to_delete_is_flagged(r2_cfg):
    old = _canary(TODAY - timedelta(days=9))
    result, _ = _run(r2_cfg, FakeR2([old], locked={old, _canary(TODAY)}))
    assert not result.ok
    assert result.details == ("lock outlasts its age",)


def test_a_second_run_the_same_day_neither_uploads_nor_reads_r2(r2_cfg):
    bucket = FakeR2([], locked={_canary(TODAY)})
    (ok, _), src = _run(r2_cfg, bucket)
    assert ok
    (ok, msg), later = _run(r2_cfg, bucket, now=NOON + 3600, state=src.state)
    assert ok and "checked" in msg
    assert later.calls == []
    assert len(bucket.puts) == 1


def test_a_missing_lock_uploads_a_canary_an_hour_after_the_confirming_one(r2_cfg):
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Autonomous-role contract (the one row that writes)
    bucket = FakeR2([], locked=set())
    state = None
    for cycle in range(36):
        (ok, _), src = _run(r2_cfg, bucket, now=NOON + cycle * 300, state=state)
        assert not ok
        state = src.state
    assert len(bucket.puts) == 4


def test_any_other_r2_refusal_is_flagged(r2_cfg):
    """R2 answers the listing and the upload, and refuses the DELETE for want of a permission."""

    class NoDelete(FakeR2):
        def send(self, method, url, headers, body=None):
            if method == "DELETE":
                raise _http_error(url, 403, "<Code>AccessDenied</Code>")
            return super().send(method, url, headers, body)

    bucket = NoDelete([], locked=set())
    result, _ = _run(r2_cfg, bucket)
    assert bucket.puts == [(_canary(TODAY), b"")]
    assert not result.ok
    assert result.details == ("request refused",)
    assert "AccessDenied" in result.msg and "holds" not in result.msg


R2_LOCKED_BODY = (
    b'<?xml version="1.0" encoding="UTF-8"?><Error><Code>ObjectLockedByBucketPolicy</Code>'
    b"<Message>Object is protected by a bucket lock rule and cannot be modified or deleted."
    b"</Message></Error>"
)


def test_r2s_lock_refusal_reads_as_held_through_the_real_transport(r2_cfg):
    """The 409's code reaches the check through `bridge.net`, which reads it from the body."""

    def opener(req, timeout=None):
        if req.get_method() == "DELETE":
            raise urllib.error.HTTPError(
                req.full_url,
                409,
                "Conflict",
                email.message.Message(),
                io.BytesIO(R2_LOCKED_BODY),
            )
        return io.BytesIO(b"<ListBucketResult></ListBucketResult>")

    ok, msg = checks.r2.check_r2_etcd_lock(
        r2_cfg, Sources(r2_cfg, opener=opener), now=NOON
    )
    assert ok, msg

"""The B2 Object Lock sweep, driven through the real B2Session over a fake transport."""

import pytest

from backup import b2_extend_retention as sweep
from lib.b2 import B2Error, B2Session

NOW = 1_800_000_000
PREFIX = sweep.BACKUPSTORE_PREFIX
BLOCK = f"{PREFIX}a1/b2/pvc-a/blocks/aa/bb/deadbeef.blk"
CFG = f"{PREFIX}a1/b2/pvc-a/backups/backup_backup-1.cfg"
LOCK_FILE = f"{PREFIX}a1/b2/pvc-a/locks/lock-1.lck"


def _auth(capabilities=("listFiles", "writeFileRetentions")):
    return {
        "apiInfo": {
            "storageApi": {
                "apiUrl": "https://api.example",
                "allowed": {
                    "buckets": [{"id": "bid", "name": "weekly"}],
                    "capabilities": list(capabilities),
                },
            }
        },
        "authorizationToken": "tok",
        "accountId": "acct",
    }


NO_DEFAULT = {"mode": None, "period": None}


def _bucket(enabled=True, retention=NO_DEFAULT):
    return {
        "buckets": [
            {
                "bucketName": "weekly",
                "fileLockConfiguration": {
                    "isClientAuthorizedToRead": True,
                    "value": {
                        "isFileLockEnabled": enabled,
                        "defaultRetention": retention,
                    },
                },
            }
        ]
    }


def _listing(*names):
    return {"files": [{"fileName": n, "fileId": f"id-{n}"} for n in names]}


class FakeTransport:
    """Answers each call from a queue, or with `update` for every retention update."""

    def __init__(self, *responses, update=None):
        self.responses = list(responses)
        self.update = update or (lambda payload: {})
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append((url.rsplit("/", 1)[-1], payload))
        if url.endswith("/b2_update_file_retention"):
            return self.update(payload)
        return self.responses.pop(0)

    def updates(self):
        return [p for api, p in self.calls if api == "b2_update_file_retention"]


def _run(transport, capsys, waits=None):
    code = sweep.main(
        [],
        _secret=lambda key: f"secret-{key}",
        _session=lambda k, a: B2Session(k, a, transport=transport),
        _now=lambda: NOW,
        _sleep=(waits if waits is not None else []).append,
    )
    out = capsys.readouterr()
    return code, out.out.strip(), out.err.strip()


def test_a_file_lock_bucket_with_no_default_has_every_object_but_a_lock_file_locked(
    capsys,
):
    transport = FakeTransport(_auth(), _bucket(), _listing(BLOCK, CFG, LOCK_FILE))
    code, out, _ = _run(transport, capsys)
    until_ms = (NOW + 7 * 86400) * 1000
    assert code == 0
    assert transport.calls[2] == (
        "b2_list_file_names",
        {"bucketId": "bid", "prefix": PREFIX, "maxFileCount": 1000},
    )
    assert transport.updates() == [
        {
            "fileName": name,
            "fileId": f"id-{name}",
            "fileRetention": {"mode": "governance", "retainUntilTimestamp": until_ms},
        }
        for name in (BLOCK, CFG)
    ]
    assert out.startswith("b2-retention: extended 2 of 2 objects to 2027-01-22T")
    assert out.endswith("0 gone, 3 Class C")


def test_a_key_without_write_file_retentions_is_blocked_on_a_locked_bucket(capsys):
    transport = FakeTransport(_auth(capabilities=("listFiles",)), _bucket())
    code, out, _ = _run(transport, capsys)
    assert code == 1
    assert out == "b2-retention: blocked: the key lacks writeFileRetentions"
    assert "b2_list_file_names" not in [api for api, _ in transport.calls]


@pytest.mark.parametrize(
    "bucket, reason",
    [
        (_bucket(enabled=False), "Object Lock is off on the bucket"),
        (
            {"buckets": [{"bucketName": "weekly"}]},
            "the key cannot read the bucket's Object Lock setting",
        ),
    ],
    ids=["lock off", "unreadable"],
)
def test_a_bucket_that_cannot_take_a_lock_fails_the_run(bucket, reason, capsys):
    transport = FakeTransport(_auth(), bucket)
    code, out, _ = _run(transport, capsys)
    assert code == 1
    assert out == f"b2-retention: blocked: {reason}"
    assert "b2_list_file_names" not in [api for api, _ in transport.calls]


@pytest.mark.parametrize(
    "auth, bucket, fault",
    [
        (
            _auth(),
            _bucket(retention={"mode": "governance", "period": None}),
            "the bucket has a governance default retention",
        ),
        (
            _auth(capabilities=("writeFileRetentions", "bypassGovernance")),
            _bucket(),
            "the key holds bypassGovernance",
        ),
    ],
    ids=["default retention", "key may bypass"],
)
def test_a_departing_bucket_or_key_is_locked_and_then_fails_the_run(
    auth, bucket, fault, capsys
):
    transport = FakeTransport(auth, bucket, _listing(BLOCK, CFG))
    code, out, _ = _run(transport, capsys)
    assert code == 1
    assert "extended 2 of 2 objects" in out
    assert f"FAILED: {fault}" in out


def test_an_empty_backup_folder_fails_the_run(capsys):
    transport = FakeTransport(_auth(), _bucket(), _listing(LOCK_FILE))
    code, out, _ = _run(transport, capsys)
    assert code == 1
    assert f"no object under {PREFIX}" in out


def test_an_object_a_prune_removed_after_the_listing_counts_as_gone(capsys):
    def update(payload):
        if payload["fileName"] == BLOCK:
            raise B2Error("HTTP 400: file_not_present", code="file_not_present")
        return {}

    transport = FakeTransport(_auth(), _bucket(), _listing(BLOCK, CFG), update=update)
    code, out, _ = _run(transport, capsys)
    assert code == 0
    assert "extended 1 of 2 objects" in out
    assert "1 gone" in out


def test_any_other_refusal_fails_the_run_and_names_the_object(capsys):
    def update(payload):
        raise B2Error("HTTP 401: unauthorized", code="unauthorized")

    transport = FakeTransport(_auth(), _bucket(), _listing(BLOCK, CFG), update=update)
    code, out, _ = _run(transport, capsys)
    assert code == 1
    assert "extended 0 of 2 objects" in out
    assert f"FAILED: 2 updates refused, first {BLOCK}: HTTP 401: unauthorized" in out


def test_only_the_objects_b2_failed_itself_are_sent_again(capsys):
    faults = {BLOCK: ["internal_error", "service_unavailable"]}

    def update(payload):
        if codes := faults.get(payload["fileName"]):
            code = codes.pop(0)
            raise B2Error(f"HTTP 503: {code}", code=code)
        return {}

    waits = []
    transport = FakeTransport(_auth(), _bucket(), _listing(BLOCK, CFG), update=update)
    code, out, _ = _run(transport, capsys, waits)
    assert code == 0
    assert "extended 2 of 2 objects" in out
    sent = [p["fileName"] for p in transport.updates()]
    assert sent == [BLOCK, CFG, BLOCK, BLOCK]
    assert waits == list(sweep.RETRY_WAITS_S)


def test_a_fault_that_outlasts_every_pass_fails_the_run_once_per_object(capsys):
    def update(payload):
        if payload["fileName"] == BLOCK:
            raise B2Error("HTTP 503: service_unavailable", code="service_unavailable")
        return {}

    transport = FakeTransport(_auth(), _bucket(), _listing(BLOCK, CFG), update=update)
    code, out, _ = _run(transport, capsys)
    assert code == 1
    assert "extended 1 of 2 objects" in out
    assert out.endswith(
        f"FAILED: 1 updates refused, first {BLOCK}: HTTP 503: service_unavailable"
    )


def test_a_failed_listing_errors_without_a_summary_line(capsys):
    def transport(url, headers, payload, timeout):
        if url.endswith("/b2_list_file_names"):
            raise B2Error("HTTP 403 from b2_list_file_names: unauthorized")
        return _auth() if "authorize" in url else _bucket()

    code = sweep.main(
        [],
        _secret=lambda key: "s",
        _session=lambda k, a: B2Session(k, a, transport=transport),
        _now=lambda: NOW,
    )
    out = capsys.readouterr()
    assert code == 75
    assert out.out == ""
    assert out.err.startswith("b2-retention: error: HTTP 403")


def test_an_update_b2_never_answered_stops_the_sweep(capsys):
    def update(payload):
        raise B2Error("B2 request failed: timed out")

    transport = FakeTransport(_auth(), _bucket(), _listing(BLOCK, CFG), update=update)
    code, out, err = _run(transport, capsys)
    assert code == 75
    assert out == ""
    assert err == "b2-retention: error: B2 request failed: timed out"
    assert len(transport.updates()) == 1

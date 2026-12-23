"""The early purge of hidden Longhorn versions, driven through the real B2Session over a fake transport."""

from backup import purge_hidden_versions as purge
from lib.b2 import B2Error, B2Session

PREFIX = purge.BACKUPSTORE_PREFIX
PRUNED = f"{PREFIX}a1/b2/pvc-a/blocks/aa/bb/pruned.blk"
LIVE = f"{PREFIX}a1/b2/pvc-a/blocks/cc/dd/live.blk"
OTHER = "kopia/p0/hidden-elsewhere"
ENV = {"B2_KEY_ID": "kid", "B2_APP_KEY": "key"}


def _auth(capabilities=("listFiles", "deleteFiles", "bypassGovernance")):
    return {
        "apiInfo": {
            "storageApi": {
                "apiUrl": "https://api.example",
                "allowed": {"buckets": [], "capabilities": list(capabilities)},
            }
        },
        "authorizationToken": "tok",
        "accountId": "acct",
    }


def _version(name, file_id, action, size=0, ts=1_800_000_000_000):
    return {
        "fileName": name,
        "fileId": file_id,
        "action": action,
        "contentLength": size,
        "uploadTimestamp": ts,
    }


# Newest first per name, as b2_list_file_versions returns them. The live name carries an older
# superseded upload, which is history of a live object and must stay. A hidden name outside the
# Longhorn prefix belongs to something else in the bucket and must stay too.
VERSIONS = {
    "files": [
        _version(OTHER, "other-hide", "hide"),
        _version(OTHER, "other-up", "upload", 40_000_000),
        _version(LIVE, "live-new", "upload", 1_000_000_000),
        _version(LIVE, "live-old", "upload", 300_000_000),
        _version(PRUNED, "pruned-hide", "hide"),
        _version(PRUNED, "pruned-up", "upload", 2_000_000_000),
    ]
}


class FakeTransport:
    def __init__(self, *responses, refused=frozenset()):
        self.responses = list(responses)
        self.refused = refused
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        api = url.rsplit("/", 1)[-1]
        self.calls.append((api, payload))
        if api == "b2_delete_file_version":
            if payload["fileId"] in self.refused:
                raise B2Error("HTTP 401: access denied", code="access_denied")
            return {}
        return self.responses.pop(0)

    def deletes(self):
        return [p for api, p in self.calls if api == "b2_delete_file_version"]


def _run(transport, capsys, argv=(), env=ENV):
    code = purge.main(
        list(argv),
        _env=env,
        _session=lambda k, a: B2Session(k, a, transport=transport),
        _bucket=lambda: "weekly",
    )
    out = capsys.readouterr()
    return code, out.out.strip(), out.err.strip()


def _buckets():
    return {"buckets": [{"bucketId": "bid"}]}


def test_a_key_belongs_to_the_volume_in_its_third_segment():
    assert purge.volume_of(PRUNED) == "pvc-a"
    assert purge.volume_of(f"{PREFIX}a1/b2/pvc-a/volume.cfg") == "pvc-a"


def test_a_key_above_the_volume_level_belongs_to_no_volume():
    assert purge.volume_of(f"{PREFIX}a1/b2") is None


def test_a_dry_run_reports_the_hidden_bytes_and_deletes_nothing(capsys):
    transport = FakeTransport(_auth(), _buckets(), VERSIONS)
    code, out, _ = _run(transport, capsys)
    assert code == 0
    assert transport.deletes() == []
    assert (
        "weekly bills 3.34 GB: 2.00 GB in 1 hidden names (purgeable), 1.00 GB current, "
        "0.30 GB superseded, 0.04 GB outside"
    ) in out
    assert "pvc-a  2000.0 MB" in out


def test_an_apply_deletes_a_pruned_name_upload_first_and_leaves_a_live_name(capsys):
    transport = FakeTransport(_auth(), _buckets(), VERSIONS)
    code, out, _ = _run(transport, capsys, ["--apply"])
    assert code == 0
    assert transport.deletes() == [
        {"fileName": PRUNED, "fileId": "pruned-up", "bypassGovernance": True},
        {"fileName": PRUNED, "fileId": "pruned-hide", "bypassGovernance": True},
    ]
    assert "deleted 2 versions, 0 already gone" in out


def test_a_refused_upload_delete_keeps_the_names_hide_marker(capsys):
    transport = FakeTransport(
        _auth(), _buckets(), VERSIONS, refused=frozenset({"pruned-up"})
    )
    code, out, _ = _run(transport, capsys, ["--apply"])
    assert code == 1
    assert [d["fileId"] for d in transport.deletes()] == ["pruned-up"]
    assert "FAILED 1, each name stays hidden and a second run retries it" in out
    assert PRUNED in out


def test_a_key_without_bypass_governance_is_refused_before_listing(capsys):
    transport = FakeTransport(_auth(("listFiles", "deleteFiles")), _buckets())
    code, out, _ = _run(transport, capsys, ["--apply"])
    assert code == 1
    assert "refused: the key lacks bypassGovernance" in out
    assert [api for api, _ in transport.calls] == [
        "b2_authorize_account",
        "b2_list_buckets",
    ]


def test_missing_credentials_exit_before_any_call(capsys):
    transport = FakeTransport()
    code, _, err = _run(transport, capsys, env={})
    assert code == 64
    assert "set B2_KEY_ID and B2_APP_KEY" in err
    assert transport.calls == []

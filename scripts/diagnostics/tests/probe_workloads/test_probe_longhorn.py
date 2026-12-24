"""`probe.py b2-longhorn`: whether each volume's data blocks reached B2.

Longhorn reports a backup `Completed` once its metadata is written, so "Completed" is not
evidence the DATA reached B2. These cover the distinction the command exists to make and the
credential-handling that keeps it safe to run.
"""

import json
import subprocess

import pytest

from diagnostics.probe_lib import b2_api, longhorn
from lib import b2 as b2_lib
from lib import observability

LSF = [
    "backupstore/volumes/aa/bb/pvc-authelia/volume.cfg;120",
    "backupstore/volumes/aa/bb/pvc-authelia/backups/backup_x.cfg;340",
    "backupstore/volumes/aa/bb/pvc-authelia/blocks/1a/2b/deadbeef.blk;2097152",
    "backupstore/volumes/aa/bb/pvc-authelia/blocks/1a/2c/cafebabe.blk;1048576",
    "backupstore/volumes/cc/dd/pvc-bento/blocks/0f/0e/f00d.blk;524288",
]


def test_b2_longhorn_lines_strips_the_prefix_and_pages():
    """Paths must come back RELATIVE to the prefix, as rclone's lsf produced them.

    B2 returns absolute names (`longhorn/backupstore/...`). Leaving them absolute matches
    none of parse_longhorn_listing's patterns, so a perfectly healthy bucket would report
    "no Longhorn backup objects" — a false data-loss alarm.
    """
    pages = [
        {
            "apiInfo": {
                "storageApi": {
                    "apiUrl": "https://api.example",
                    "allowed": {"buckets": [{"id": "b", "name": "bucket"}]},
                }
            },
            "authorizationToken": "tok",
            "accountId": "acct",
        },
        {
            "files": [
                {
                    "fileName": "longhorn/backupstore/volumes/aa/bb/pvc-x/blocks/1/2/a.blk",
                    "contentLength": 2097152,
                }
            ],
            "nextFileName": "more",
        },
        {
            "files": [
                {
                    "fileName": "longhorn/backupstore/volumes/aa/bb/pvc-x/volume.cfg",
                    "contentLength": 120,
                }
            ]
        },
    ]
    calls = iter(pages)
    lines = b2_api.b2_longhorn_lines(
        "k", "s", "bucket", "longhorn", _transport=lambda *_args: next(calls)
    )
    assert lines == [
        "backupstore/volumes/aa/bb/pvc-x/blocks/1/2/a.blk;2097152",
        "backupstore/volumes/aa/bb/pvc-x/volume.cfg;120",
    ]
    # The whole point: these lines survive the parser that the real command feeds them to.
    vols = b2_api.parse_longhorn_listing(lines)
    assert vols["pvc-x"]["blocks"] == 1 and vols["pvc-x"]["cfgs"] == 1


def test_b2_longhorn_lines_exits_on_a_b2_error_rather_than_returning_a_partial_listing():
    """A cap refusal on page two must not read as a store holding only page one."""
    responses = [
        {
            "apiInfo": {
                "storageApi": {
                    "apiUrl": "https://api",
                    "allowed": {"buckets": [{"id": "bid", "name": "bucket"}]},
                }
            },
            "authorizationToken": "t",
        },
        {
            "files": [{"fileName": "longhorn/a", "contentLength": 1}],
            "nextFileName": "b",
        },
    ]

    def fake(*_args):
        if responses:
            return responses.pop(0)
        raise b2_lib.B2Error(
            "HTTP 403: transaction_cap_exceeded", code="transaction_cap_exceeded"
        )

    with pytest.raises(SystemExit, match="transaction_cap_exceeded"):
        b2_api.b2_longhorn_lines("k", "s", "bucket", _transport=fake)


def test_parse_longhorn_listing_separates_data_from_metadata():
    vols = b2_api.parse_longhorn_listing(LSF)
    assert vols["pvc-authelia"]["blocks"] == 2
    assert vols["pvc-authelia"]["block_bytes"] == 2097152 + 1048576
    assert vols["pvc-authelia"]["cfgs"] == 2
    assert vols["pvc-bento"]["blocks"] == 1


def test_parse_longhorn_listing_ignores_unrelated_and_malformed_lines():
    vols = b2_api.parse_longhorn_listing(
        ["", "   ", "kopia/p1234.f;99", "backupstore/volumes/aa;10", "no-semicolon"]
    )
    assert vols == {}


def test_format_longhorn_summary_fails_when_a_volume_has_no_data_blocks():
    """Metadata without blocks is the silent-corruption case worth exiting non-zero on."""
    vols = {"pvc-empty": {"blocks": 0, "block_bytes": 0, "cfgs": 3}}
    text, code = b2_api.format_longhorn_summary(vols, {})
    assert code == 1
    assert "NO DATA BLOCKS" in text and "pvc-empty" in text


def test_format_longhorn_summary_passes_when_every_volume_has_blocks():
    text, code = b2_api.format_longhorn_summary(b2_api.parse_longhorn_listing(LSF), {})
    assert code == 0
    assert "pvc-authelia" in text and "NO DATA BLOCKS" not in text


def test_format_longhorn_summary_ignores_an_empty_volume_that_backs_up_off_b2():
    """A volume moved to the R2 tier leaves its B2 volume.cfg behind with no blocks."""
    vols = {"pvc-moved": {"blocks": 0, "block_bytes": 0, "cfgs": 1}}
    text, code = b2_api.format_longhorn_summary(vols, {"pvc-moved": "r2"})
    assert code == 0
    assert "NO DATA BLOCKS" not in text and "pvc-moved (target r2)" in text


@pytest.mark.parametrize("target", ["default", ""])
def test_format_longhorn_summary_still_fails_an_empty_volume_on_b2_or_no_target(target):
    vols = {"pvc-empty": {"blocks": 0, "block_bytes": 0, "cfgs": 1}}
    text, code = b2_api.format_longhorn_summary(vols, {"pvc-empty": target})
    assert code == 1 and "NO DATA BLOCKS for: pvc-empty" in text


def test_format_longhorn_summary_treats_no_objects_as_failure():
    text, code = b2_api.format_longhorn_summary({}, {})
    assert code == 1 and "no Longhorn backup objects" in text


def _volume_targets(returncode, stdout, stderr=""):
    result = subprocess.CompletedProcess([], returncode, stdout, stderr)
    return longhorn.volume_backup_targets(_run=lambda *_args: result)


def test_volume_backup_targets_reads_the_spec_field():
    items = [
        {"metadata": {"name": "pvc-b2"}, "spec": {"backupTargetName": "default"}},
        {"metadata": {"name": "pvc-r2"}, "spec": {"backupTargetName": "r2"}},
        {"metadata": {"name": "pvc-no-target"}, "spec": {}},
    ]

    assert _volume_targets(0, json.dumps({"items": items})) == {
        "pvc-b2": "default",
        "pvc-r2": "r2",
        "pvc-no-target": "",
    }


@pytest.mark.parametrize(
    "answer",
    [(1, "", "Error from server (Forbidden)"), (0, "not json")],
    ids=["failed", "not-json"],
)
def test_volume_targets_that_were_not_read_are_unreadable(answer):
    """Without the targets, an R2 volume's leftover B2 metadata reads as a lost backup."""
    with pytest.raises(observability.Unreadable):
        _volume_targets(*answer)


def _inventory_bucket():
    """The `k3s_longhorn_b2_bucket` value the repo's shared vars hold, or None if they hold none."""
    from lib.estate import shared_vars

    return shared_vars().get("k3s_longhorn_b2_bucket")


def _bucket_b2_was_asked_for(monkeypatch, tmp_path):
    """Run `b2-longhorn` up to its B2 bucket lookup, and return the bucket name it sent.

    A fake `sops` answers every key, the bucket included, so a run that still decrypts the
    bucket sends `bucket-from-sops`. B2 itself is faked at `urlopen`: the authorize names no
    bucket, so the run looks one up by name, and the lookup fails, which stops the run before
    the cluster read.
    """
    import urllib.error
    import urllib.request

    from diagnostics.probe_lib import subcommands
    from lib import proc_testing

    stubs = proc_testing.fake_bin(
        tmp_path / "bin",
        sops='case "$3" in *_bucket*) echo bucket-from-sops ;; *) echo stub-value ;; esac\n',
    )
    monkeypatch.setenv("PATH", proc_testing.path_with(stubs))
    asked = []

    class _Authorized:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return json.dumps(
                {
                    "accountId": "acct",
                    "authorizationToken": "tok",
                    "apiInfo": {
                        "storageApi": {"apiUrl": "https://api.example", "allowed": {}}
                    },
                }
            ).encode()

    def urlopen(request, timeout=None):
        if request.data is None:
            return _Authorized()
        asked.append(json.loads(request.data)["bucketName"])
        raise urllib.error.URLError("lookup stopped by the test")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    ns = subcommands.build_parser().parse_args(["b2-longhorn"])
    with pytest.raises(observability.Unreadable, match="lookup stopped by the test"):
        longhorn.run_b2_longhorn(ns)
    assert len(asked) == 1
    return asked[0]


def test_b2_listing_asks_for_the_bucket_named_in_inventory_not_the_sops_one(
    monkeypatch, tmp_path
):
    bucket = _bucket_b2_was_asked_for(monkeypatch, tmp_path)
    assert bucket != "bucket-from-sops"
    assert bucket == _inventory_bucket()


def test_b2_longhorn_dry_run_names_the_real_bucket_without_an_age_key(
    monkeypatch, tmp_path, capsys
):
    """The claude user holds no age key, and its dry-run still names the bucket it would list."""
    from diagnostics.probe_lib import subcommands
    from lib import proc_testing

    stubs = proc_testing.fake_bin(
        tmp_path / "bin", sops="echo no age key >&2\nexit 1\n"
    )
    monkeypatch.setenv("PATH", proc_testing.path_with(stubs))
    ns = subcommands.build_parser().parse_args(["--dry-run", "b2-longhorn"])
    assert longhorn.run_b2_longhorn(ns) == 0
    out = capsys.readouterr().out
    assert "<longhorn_b2_bucket>" not in out
    bucket = _inventory_bucket()
    assert bucket, "no shared vars file defines k3s_longhorn_b2_bucket"
    assert f"bucket={bucket} " in out

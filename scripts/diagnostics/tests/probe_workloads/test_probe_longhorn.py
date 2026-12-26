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

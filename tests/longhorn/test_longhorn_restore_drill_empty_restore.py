"""A restore that brings nothing back fails, run end to end against the rendered drill.

The drill's stamps are what the backup alerts read, so an empty restore must write neither.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_empty_restore.py
"""

from pathlib import Path

import pytest

from _restore_drill import harness


@pytest.mark.parametrize(
    ("counts", "message"),
    [
        pytest.param("files=0 bytes=0", "has no files", id="no-files"),
        pytest.param("files=5 bytes=0", "under the", id="files-that-hold-no-bytes"),
    ],
)
def test_a_volume_that_restores_empty_fails_and_stamps_nothing(
    tmp_path: Path, counts: str, message: str
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#Two bounds: operator pin, one retry
    run = harness(tmp_path, ["authelia-config"])
    probe = (
        f"{counts}\nsqlite_checked=0 sqlite_bad=0\npostgres_checked=0 postgres_bad=0"
    )
    proc = run(restore="pass", env={"K3S_STUB_PROBE": probe})
    assert proc.returncode == 1
    assert "authelia-config" in proc.stderr and message in proc.stderr, proc.stderr
    assert "last-success" not in run.cm
    assert "success.authelia-config" not in run.cm

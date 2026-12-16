"""The track-fetch sidecar's cleanup of downloads the library never took.

A test cannot set a file's change time, so each one passes a `now` measured from it.

Run: uv run pytest k8s/roles/slskd/tests/test_downloads_dir.py
"""

import os
from pathlib import Path

import downloads_dir

MONTH = 30 * 86400


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"audio")
    return path


def _later(path: Path) -> float:
    return path.stat().st_ctime + MONTH + 60


def test_an_old_unlinked_file_is_deleted_and_an_imported_one_is_kept(tmp_path):
    root = tmp_path / "slskd"
    refused = _file(root / "failed_imports" / "Album" / "01.flac")
    imported = _file(root / "Other" / "01.flac")
    os.link(imported, tmp_path / "library.flac")

    notes = downloads_dir.prune(root, MONTH, _later(imported), dry_run=False)

    assert not refused.exists() and imported.exists()
    assert notes[0] == "deleted unlinked download failed_imports/Album/01.flac"
    assert not refused.parent.exists()
    assert (root / "failed_imports").is_dir()


def test_a_file_younger_than_the_age_is_kept(tmp_path):
    young = _file(tmp_path / "Album" / "01.flac")
    now = young.stat().st_ctime + 60
    assert downloads_dir.prune(tmp_path, MONTH, now, dry_run=False) == []
    assert young.exists()


def test_a_dry_run_names_the_file_and_keeps_it(tmp_path):
    old = _file(tmp_path / "Album" / "01.flac")
    notes = downloads_dir.prune(tmp_path, MONTH, _later(old), dry_run=True)
    assert notes[0] == "WOULD delete unlinked download Album/01.flac"
    assert old.exists()


def test_a_symlink_is_left_and_its_target_outside_the_root_is_not_touched(tmp_path):
    outside = _file(tmp_path / "library" / "01.flac")
    root = tmp_path / "slskd"
    root.mkdir()
    (root / "link.flac").symlink_to(outside)
    (root / "folder").symlink_to(outside.parent, target_is_directory=True)
    assert downloads_dir.prune(root, MONTH, _later(outside), dry_run=False) == []
    assert outside.exists() and (root / "link.flac").is_symlink()

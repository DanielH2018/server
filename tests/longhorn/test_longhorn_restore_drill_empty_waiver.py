"""The empty-content waiver, run end to end against the rendered drill.

Check 7 reads `last-success` and check 8 reads `success.<pvc>`, so a waiver that fires wrongly
writes both for a restore that brought nothing back. The waiver takes a declared name AND a source
volume still under a ceiling: a waiver by name alone would stamp success on an empty restore the
day n8n-files starts holding data.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_empty_waiver.py
"""

from pathlib import Path

import pytest

from _helpers import K8S_ROLES, load_yaml
from _restore_drill import DRILL_DEFAULTS, harness
from lib.json_types import as_object

# n8n-files' own recorded actualSize, the reading the ceiling was derived from.
RECORDED_BARE_EXT4_BYTES = 51712000
EMPTY_PROBE = (
    "files=0 bytes=0\nsqlite_checked=0 sqlite_bad=0\npostgres_checked=0 postgres_bad=0"
)


def _ceiling() -> int:
    defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    return defaults["k3s_longhorn_restore_drill_empty_ok_max_actual_bytes"]


def _declared() -> str:
    defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    declared = defaults["k3s_longhorn_restore_drill_empty_ok_pvcs"]
    assert declared, (
        "no volume is declared may-be-empty — this suite has nothing to exercise"
    )
    return declared[0]


def test_a_still_empty_declared_volume_passes_and_stamps(tmp_path: Path) -> None:
    """CLEAN half: the waiver's whole point, at the size the declaring volume actually reads."""
    pvc = _declared()
    run = harness(tmp_path, [pvc], actual_sizes={pvc: RECORDED_BARE_EXT4_BYTES})
    proc = run(restore="pass", env={"K3S_STUB_PROBE": EMPTY_PROBE})
    assert proc.returncode == 0, proc.stderr
    assert "last-success" in run.cm
    assert f"success.{pvc}" in run.cm


def test_a_filled_declared_volume_fails_and_stamps_nothing(tmp_path: Path) -> None:
    """FLAGGED half: over the ceiling, an empty restore is a failure and proves nothing."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#Three bounds: operator pin, empty-restore waiver, one retry
    pvc = _declared()
    run = harness(tmp_path, [pvc], actual_sizes={pvc: _ceiling() + 1})
    proc = run(restore="pass", env={"K3S_STUB_PROBE": EMPTY_PROBE})
    assert proc.returncode == 1
    assert "the waiver does not apply" in proc.stderr, proc.stderr
    # Neither stamp: check 7 would read the first as the nightly drill being alive and check 8 the
    # second as the volume restoring, off a run that brought back nothing.
    assert "last-success" not in run.cm
    assert f"success.{pvc}" not in run.cm


@pytest.mark.parametrize(
    ("counts", "message"),
    [
        pytest.param("files=0 bytes=0", "has no files", id="no-files"),
        pytest.param("files=5 bytes=0", "under the", id="files-that-hold-no-bytes"),
    ],
)
def test_an_undeclared_volume_that_restores_empty_fails_and_stamps_nothing(
    tmp_path: Path, counts: str, message: str
) -> None:
    """The source volume is under the ceiling, so only its name keeps the waiver off."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#Three bounds: operator pin, empty-restore waiver, one retry
    run = harness(tmp_path, ["authelia-config"])
    probe = EMPTY_PROBE.replace("files=0 bytes=0", counts)
    proc = run(restore="pass", env={"K3S_STUB_PROBE": probe})
    assert proc.returncode == 1
    assert "authelia-config" in proc.stderr and message in proc.stderr, proc.stderr
    assert "last-success" not in run.cm
    assert "success.authelia-config" not in run.cm


def test_vaultwarden_is_waived_only_while_it_has_no_replicas() -> None:
    """A vault small enough to stay under the ceiling would pass an empty restore unnoticed."""
    defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    declared = defaults["k3s_longhorn_restore_drill_empty_ok_pvcs"]
    vaultwarden: dict = as_object(
        load_yaml(K8S_ROLES / "vaultwarden" / "defaults" / "main.yml"),
        "vaultwarden defaults/main.yml",
    )
    replicas = vaultwarden["vaultwarden_k8s_replicas"]
    assert replicas == 0 or "vaultwarden-data" not in declared

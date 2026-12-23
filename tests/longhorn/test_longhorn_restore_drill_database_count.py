"""The restore drill's database-count check: a volume may not hold fewer databases than its stamp.

A database that is missing, or that lost its header and has no sidecar, is invisible to the
probe's integrity checks. The count is what notices it. Each test runs the whole rendered drill
against a stub `kubectl`, because the claim is about what a second turn stamps.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_database_count.py
"""

import json
import re
import subprocess
from pathlib import Path

import pytest

from _helpers import load_yaml
from _restore_drill import DRILL_DEFAULTS, Harness, harness
from lib.json_types import as_object
from test_every_longhorn_pvc_has_a_tier import longhorn_pvcs_by_role

PVC = "some-config"
WORKSPACE = "jupyterlab-work"


def _turn(
    run: Harness, sqlite: int, postgres: int, sqlite_bad: int = 0
) -> subprocess.CompletedProcess:
    log = (
        f"files=3 bytes=4096\nsqlite_checked={sqlite} sqlite_bad={sqlite_bad}\n"
        f"postgres_checked={postgres} postgres_bad=0"
    )
    return run(restore="pass", env={"K3S_STUB_PROBE": log})


def _counts(run: Harness, pvc: str = PVC) -> tuple[str, str]:
    """The SQLite and the Postgres stamp of `pvc`, without their epochs."""
    sqlite, postgres = (run.cm[f"{kind}.{pvc}"] for kind in ("sqlite", "postgres"))
    return sqlite.split(" ", 1)[1], postgres.split(" ", 1)[1]


@pytest.mark.parametrize(
    ("sqlite", "postgres", "kind"), [(1, 1, "sqlite"), (2, 0, "postgres")]
)
def test_a_volume_with_one_database_fewer_fails_and_keeps_its_stamps(
    tmp_path: Path, sqlite: int, postgres: int, kind: str
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#The probe checks every SQLite file and Postgres directory
    run = harness(tmp_path, [PVC])
    assert _turn(run, 2, 1).returncode == 0
    before = {k: v for k, v in run.cm.items() if not k.startswith("attempts.")}

    proc = _turn(run, sqlite, postgres)
    assert proc.returncode == 1
    after = {k: v for k, v in run.cm.items() if not k.startswith("attempts.")}
    assert after == before

    command = re.search(r"sudo k3s kubectl .* -p '([^']+)'", proc.stderr)
    assert command, proc.stderr
    assert json.loads(command.group(1)) == {"data": {f"{kind}.{PVC}": None}}


@pytest.mark.parametrize("corrupt_turn", [1, 2, 3])
def test_a_corrupt_turn_leaves_the_last_passed_count_as_the_baseline(
    tmp_path: Path, corrupt_turn: int
) -> None:
    """A failed turn's count, higher or lower, never decides whether a later turn passes."""
    run = harness(tmp_path, [PVC])
    assert _turn(run, 2, 0).returncode == 0
    assert _turn(run, corrupt_turn, 0, sqlite_bad=1).returncode == 1
    assert _turn(run, 1, 0).returncode == 1
    proc = _turn(run, 2, 0)
    assert proc.returncode == 0, proc.stderr


def test_a_corrupt_first_turn_sets_no_baseline(tmp_path: Path) -> None:
    run = harness(tmp_path, [PVC])
    assert _turn(run, 2, 0, sqlite_bad=1).returncode == 1
    proc = _turn(run, 1, 0)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(("sqlite", "postgres"), [(2, 1), (3, 2)])
def test_an_equal_or_higher_count_passes_and_updates_the_stamps(
    tmp_path: Path, sqlite: int, postgres: int
) -> None:
    run = harness(tmp_path, [PVC])
    run.seed({f"sqlite.{PVC}": "1700000000 checked=2"})
    run.seed({f"postgres.{PVC}": "1700000000 checked=1"})
    proc = _turn(run, sqlite, postgres)
    assert proc.returncode == 0, proc.stderr
    assert _counts(run) == (f"checked={sqlite}", f"checked={postgres}")
    assert not run.cm[f"sqlite.{PVC}"].startswith("1700000000 ")
    assert not run.cm[f"postgres.{PVC}"].startswith("1700000000 ")


def test_a_workspace_volume_may_hold_fewer_databases(tmp_path: Path) -> None:
    run = harness(tmp_path, [WORKSPACE])
    assert _turn(run, 2, 1).returncode == 0
    proc = _turn(run, 1, 0)
    assert proc.returncode == 0, proc.stderr
    assert _counts(run, WORKSPACE) == ("checked=1", "checked=0")


def test_every_exempt_workspace_is_a_declared_claim() -> None:
    """A renamed claim would lose its exemption and leave a name here that exempts nothing."""
    defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    exempt = {
        f"homelab/{pvc}"
        for pvc in defaults["k3s_longhorn_restore_drill_workspace_pvcs"]
    }
    by_role = longhorn_pvcs_by_role()
    assert f"homelab/{WORKSPACE}" in exempt
    assert exempt <= by_role["jupyterlab"] | by_role["code-server"]

#!/usr/bin/env python3
"""The restore drill's operator pin path: one volume on demand, without steering the rotation.

`PIN=<pvc> longhorn-restore-drill.sh` drills that one volume. The operator does not have to
backdate its attempt stamp to make the next nightly run pick it.

These tests RUN the rendered script rather than grep it, through the shared harness in
`_restore_drill.py`.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_operator_pin.py
"""

from pathlib import Path

import pytest

from _restore_drill import harness
from _restore_drill import selected

OLDEST = "a-config"  # the rotation's own pick: oldest attempt stamp
PINNED = "b-config"  # attempted more recently, so never the rotation's pick
UNBACKED = "c-config"  # in a backup group but with no Completed backup


@pytest.fixture
def drill(tmp_path: Path):
    run = harness(tmp_path, [OLDEST, PINNED, UNBACKED], backed=[OLDEST, PINNED])
    # Both attempts succeeded, so neither is owed a retry that would outrank the rotation's pick.
    for pvc, when in ((OLDEST, 1_700_000_000), (PINNED, 1_750_000_000)):
        run.seed({f"attempts.{pvc}": when, f"success.{pvc}": when})
    return run


def _attempted(run, pvc: str) -> int:
    return run.epoch(f"attempts.{pvc}")


def test_nightly_run_drills_the_rotations_own_pick(drill) -> None:
    """Control: with no pin the least-recently-attempted volume is selected."""
    assert selected(drill, drill()) == OLDEST


@pytest.mark.parametrize(
    "pin",
    [
        pytest.param({"argv": [PINNED]}, id="as-an-argument"),
        pytest.param({"env": {"RESTORE_DRILL_PIN": PINNED}}, id="in-the-environment"),
    ],
)
def test_a_pin_drills_that_volume_not_the_rotations_pick(drill, pin: dict) -> None:
    """The oldest volume's stamp stays, so the rotation still picks it next."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#Three bounds: operator pin, empty-restore waiver, one retry
    before = _attempted(drill, OLDEST)
    assert selected(drill, drill(**pin)) == PINNED
    assert _attempted(drill, OLDEST) == before


def test_pin_leaves_the_published_candidate_list_whole(drill) -> None:
    """Check 8 sizes its coverage window from this file; a one-line list would shrink it."""
    drill([PINNED])
    assert drill.cm["candidates"].split() == [OLDEST, PINNED]


def test_operator_pin_writes_the_volume_stamp_but_not_the_liveness_stamp(drill) -> None:
    """The issue's verify-by: `success.<pvc>` is written.

    `last-success` is check 7's "is the nightly drill alive", and a hand run must not refresh
    it over a dead cron.
    """
    proc = drill([PINNED], restore="pass")
    assert proc.returncode == 0, proc.stderr
    assert f"success.{PINNED}" in drill.cm
    assert "last-success" not in drill.cm

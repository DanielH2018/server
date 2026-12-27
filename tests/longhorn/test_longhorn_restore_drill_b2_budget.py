#!/usr/bin/env python3
"""The restore drill stays inside B2's daily download cap, and says so when B2 refuses a read.

On 2026-12-27 two B2 restores spent the cap 20 minutes before the weekly backup, which then
failed on all three of its volumes (#13712). These tests RUN the rendered script through the
shared harness in `_restore_drill.py`, with its clock fixed at noon.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_b2_budget.py
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from _helpers import load_yaml
from _restore_drill import DRILL_DEFAULTS, Harness, harness, selected
from lib.json_types import as_object

_NOON = int(datetime(2026, 12, 28, 12, tzinfo=UTC).timestamp())
_MIDNIGHT = _NOON - 12 * 3600
_CLOCK = {"BASH_FUNC_date%%": f"() {{ printf '%s' {_NOON}; }}"}
_LONG_AGO = _NOON - 20 * 86400

_defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
BUDGET = _defaults["k3s_longhorn_restore_drill_b2_daily_budget_bytes"]

FIRST = "a-first"  # the day's first restore, from B2
LARGE = (
    "b-large"  # B2, larger than the whole budget, and always the least recently tried
)
SMALL = "c-small"  # B2, a quarter of the budget
ON_R2 = "d-on-r2"  # R2, the most recently tried


def _drill(
    tmp_path: Path, first_size: int, first_at: int, passed: bool = True
) -> Harness:
    run = harness(
        tmp_path,
        [FIRST, LARGE, SMALL, ON_R2],
        on_r2={ON_R2},
        backup_sizes={FIRST: first_size, LARGE: BUDGET + 1, SMALL: BUDGET // 4},
    )
    for age, pvc in enumerate((LARGE, SMALL, ON_R2)):
        run.seed(
            {f"attempts.{pvc}": _LONG_AGO + age, f"success.{pvc}": _LONG_AGO + age}
        )
    run.seed(
        {
            f"attempts.{FIRST}": first_at,
            f"success.{FIRST}": first_at if passed else _LONG_AGO,
        }
    )
    return run


@pytest.mark.parametrize(
    ("first_size", "first_at", "picked"),
    [
        pytest.param(BUDGET + 1, _MIDNIGHT, ON_R2, id="large-first-leaves-only-r2"),
        pytest.param(
            BUDGET // 2, _MIDNIGHT, SMALL, id="small-first-leaves-a-small-one"
        ),
        pytest.param(
            BUDGET + 1, _MIDNIGHT - 1, LARGE, id="a-new-day-takes-a-large-one"
        ),
    ],
)
def test_the_second_run_of_a_day_restores_only_what_the_budget_leaves(
    tmp_path: Path, first_size: int, first_at: int, picked: str
) -> None:
    run = _drill(tmp_path, first_size, first_at)
    assert selected(run, run(env=_CLOCK)) == picked


def test_a_restore_that_failed_today_waits_for_the_next_day_to_be_retried(
    tmp_path: Path,
) -> None:
    """The retry would fit the budget, but the failure may be the cap itself."""
    run = _drill(tmp_path, BUDGET // 4, _MIDNIGHT, passed=False)
    assert selected(run, run(env=_CLOCK)) == ON_R2

    (tmp_path / "next-day").mkdir()
    run = _drill(tmp_path / "next-day", BUDGET // 4, _MIDNIGHT - 1, passed=False)
    assert selected(run, run(env=_CLOCK)) == FIRST


def test_a_pinned_run_ignores_the_budget_and_counts_against_it(tmp_path: Path) -> None:
    spent = _drill(tmp_path, BUDGET, _MIDNIGHT)
    assert selected(spent, spent([LARGE], env=_CLOCK)) == LARGE

    (tmp_path / "fresh-day").mkdir()
    fresh = _drill(tmp_path / "fresh-day", BUDGET, _MIDNIGHT - 1)
    assert selected(fresh, fresh([SMALL], env=_CLOCK)) == SMALL
    assert selected(fresh, fresh(env=_CLOCK)) == ON_R2


def test_a_run_with_nothing_left_to_restore_skips_without_failing(
    tmp_path: Path,
) -> None:
    run = harness(tmp_path, [FIRST], backup_sizes={FIRST: BUDGET})
    run.seed({f"attempts.{FIRST}": _MIDNIGHT, f"success.{FIRST}": _MIDNIGHT})
    proc = run(env=_CLOCK)
    assert proc.returncode == 0, proc.stderr
    assert "SKIP: today's B2 budget is spent" in proc.stdout
    assert not [call for call in run.calls if "apply -f" in call]


# What Longhorn v1.13.1 records when B2 refuses the read of `volume.cfg`, and of a block.
_NO_VOLUME_CFG = (
    "replica r-1 failed the restore: cannot find "
    "backupstore/volumes/73/20/pvc-a-first/volume.cfg in backupstore"
)
_CAP = "replica r-1 failed the restore: download bandwidth or transaction (Class B) cap exceeded"


def _record_event(run: Harness, message: str, at: int = _NOON) -> None:
    stamp = datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    event = {"reason": "FailedRestore", "lastTimestamp": stamp, "message": message}
    (run.fixtures / "events.json").write_text(json.dumps({"items": [event]}))


def _waiting(on_sleep: str) -> dict[str, str]:
    """A restore that never finishes unless `on_sleep`, which runs between polls, changes that."""
    return {
        **_CLOCK,
        "K3S_STUB_VOLSTATE": "detached true",
        "BASH_FUNC_sleep%%": f"() {{ {on_sleep}; }}",
    }


def test_a_capped_retry_stops_at_once_and_is_not_recorded_as_a_failed_restore(
    tmp_path: Path,
) -> None:
    """Check 13 pages a volume whose `failing.<pvc>` is newer than its last pass."""
    run = _drill(tmp_path, BUDGET // 4, _MIDNIGHT - 1, passed=False)
    _record_event(run, _CAP)
    proc = run(restore="pass", env=_waiting("exit 9"))
    assert proc.returncode == 1
    assert "daily cap is spent" in proc.stderr and "NOT TESTED" in proc.stderr
    assert _CAP in proc.stderr
    assert run.epoch(f"failing.{FIRST}") <= run.epoch(f"success.{FIRST}")
    assert run.epoch(f"retries.{FIRST}") == _NOON


def test_a_retry_that_never_reads_volume_cfg_names_the_cap_and_still_pages(
    tmp_path: Path,
) -> None:
    """A lost file reads the same as a spent cap, so check 13 keeps its stamp."""
    run = _drill(tmp_path, BUDGET // 4, _MIDNIGHT - 1, passed=False)
    _record_event(run, _NO_VOLUME_CFG)
    past_timeout = _NOON + _defaults["k3s_longhorn_restore_drill_timeout_s"] + 1
    proc = run(
        restore="pass", env=_waiting(f"date() {{ printf '%s' {past_timeout}; }}")
    )
    assert proc.returncode == 1
    assert "NOT TESTED" in proc.stderr and "Caps & Alerts" in proc.stderr, proc.stderr
    assert _NO_VOLUME_CFG in proc.stderr
    assert run.epoch(f"failing.{FIRST}") == _NOON


@pytest.mark.parametrize(
    ("message", "on_r2", "at"),
    [
        pytest.param(_NO_VOLUME_CFG, set(), _NOON, id="longhorn-retried-past-it"),
        pytest.param(_CAP, {FIRST}, _NOON, id="r2-has-no-cap"),
        pytest.param(_CAP, set(), _NOON - 1, id="an-earlier-runs-event"),
    ],
)
def test_a_restore_error_that_is_not_this_runs_cap_does_not_end_the_wait(
    tmp_path: Path, message: str, on_r2: set[str], at: int
) -> None:
    run = harness(tmp_path, [FIRST], on_r2=on_r2)
    _record_event(run, message, at)
    proc = run(restore="pass", env=_waiting('K3S_STUB_VOLSTATE="detached false"'))
    assert proc.returncode == 0, proc.stderr

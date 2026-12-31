"""The Prometheus reads every rollup shares: the held window, the gap measure and the retries.

`fixtures/prom-2026-11-17-node-load5.json` is a range query's `result` list for 2026-11-17 UTC,
recorded from the live Prometheus with `prom_rollup.fetch_range`.
"""

import io
import json
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from dags.homelab_warehouse import prom_rollup as pr
from dags.homelab_warehouse.warehouse import DayNotHeld

DAY = date(2026, 11, 17)
WINDOW = pr.DayWindow.for_day(DAY)
FIXTURES = Path(__file__).parent / "fixtures"


def recorded(name: str) -> list[dict]:
    return json.loads((FIXTURES / f"prom-2026-11-17-{name}.json").read_text())


def test_a_day_is_loaded_only_once_complete_and_only_while_prometheus_holds_all_of_it():
    oldest = datetime(2026, 10, 28, 3, tzinfo=timezone.utc)
    now = datetime(2026, 11, 19, 1, tzinfo=timezone.utc)

    assert not pr.in_backfill_window(date(2026, 10, 28), now, oldest)
    assert pr.in_backfill_window(date(2026, 10, 29), now, oldest)
    assert pr.in_backfill_window(date(2026, 11, 18), now, oldest)
    assert not pr.in_backfill_window(date(2026, 11, 19), now, oldest)


def test_max_gap_counts_missing_steps_at_both_ends_of_the_day():
    timestamps = range(WINDOW.start + 600, WINDOW.end - 120 + 1, pr.STEP_S)

    assert pr.max_gap_s(timestamps, WINDOW) == 600
    assert pr.max_gap_s([], WINDOW) == 86400


def _opener(outcomes: list):
    calls = []

    def opener(url, timeout):
        calls.append(url)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return io.BytesIO(json.dumps(outcome).encode())

    return opener


def test_a_refused_connection_is_retried_until_prometheus_answers():
    answer = {"status": "success", "data": {"result": recorded("node-load5")}}
    opener = _opener(
        [urllib.error.URLError("refused"), urllib.error.URLError("refused"), answer]
    )
    slept = []

    result = pr.fetch_range(pr.PROM_URL, "node_load5", WINDOW, opener, slept.append)

    assert result == recorded("node-load5")
    assert slept == [pr.CONNECT_BACKOFF_S, 2 * pr.CONNECT_BACKOFF_S]


def test_a_day_is_held_only_while_prometheus_holds_its_baseline_too():
    day = date(2026, 11, 10)
    oldest = datetime(2026, 11, 9, tzinfo=timezone.utc).timestamp()
    sample = {"metric": {}, "value": [0, str(oldest)]}
    answer = {"status": "success", "data": {"result": [sample]}}
    opener = _opener([answer, answer])

    window = pr.held_window(day, timedelta(days=1), opener)

    assert window == pr.DayWindow.for_day(day)
    with pytest.raises(
        DayNotHeld, match=r"holds samples from 2026-11-09 .* reads from 2026-11-02"
    ):
        pr.held_window(day, timedelta(days=8), opener)

"""Tests for `probe.py queue-wait`.

Each day is built from `ledger.annotation_line` output under the syslog prefix Loki stores, so
the writer's field names and the reader's stay one pair.
"""

from datetime import date

from deploy_tools.land_lib.ledger import Ledger, annotation_line, read_annotations
from diagnostics.probe_lib import queue_wait
from lib.exit_codes import PROBE_FAILED, PROBE_NOT_APPLICABLE, PROBE_OK

DAY = date(2026, 12, 3)


def _line(pr: int, wait_merge: int | None, turn_wait: int | None, batched=None) -> str:
    ledger = Ledger(
        pr=str(pr), t_start=0.0, turn_wait=turn_wait, batched=batched, verdict="settled"
    )
    if wait_merge is not None:
        ledger.t_merged = float(wait_merge)
    return (
        f"2026-12-03T12:00:00Z daniel-box landing-annotation: "
        f"{annotation_line(ledger, 0, 900.0)}"
    )


def _report(lines: list[str]) -> tuple[list[str], int]:
    return queue_wait.report(DAY, queue_wait.measure(read_annotations(lines)))


def test_a_day_whose_members_waited_inside_their_batch_run_is_clean():
    # 60 holders that waited 100 s of 600, 60 members whose 500 s wait was their batch's run.
    holders = [_line(pr, 600, 100) for pr in range(60)]
    members = [_line(pr, 600, 500, batched=480) for pr in range(60, 120)]
    lines, rc = _report(holders + members)
    assert rc == PROBE_OK
    assert lines == [
        "2026-12-03 UTC: 120 landing attempts, 120 merged; queue wait 10% of "
        "arm-to-merge (bar under 50%), p90 100 s (bar under 600 s)"
    ]


def test_a_day_whose_turn_wait_is_queueing_is_flagged():
    lines, rc = _report([_line(pr, 1000, 700) for pr in range(120)])
    assert rc == PROBE_FAILED
    assert lines[1:] == [
        "misses the bar: queue wait is 70% of arm-to-merge",
        "misses the bar: queue wait p90 is 700 s",
    ]


def test_a_day_with_fewer_than_100_attempts_does_not_apply():
    lines, rc = _report([_line(pr, 600, 100) for pr in range(99)])
    assert rc == PROBE_NOT_APPLICABLE
    assert lines[1] == "the bar reads a day with 100 or more attempts"


def test_an_attempt_that_merged_nothing_counts_as_an_attempt_only():
    merged = [_line(pr, 600, 100) for pr in range(100)]
    refused = [_line(pr, None, 3000) for pr in range(100, 110)]
    lines, rc = _report(merged + refused)
    assert rc == PROBE_OK
    assert lines[0].startswith("2026-12-03 UTC: 110 landing attempts, 100 merged;")


def test_the_test_prs_the_landings_board_drops_are_not_counted():
    tests = [_line(pr, 600, 3000) for pr in (939, 999, 999999)]
    lines, rc = _report([_line(pr, 600, 100) for pr in range(100)] + tests)
    assert rc == PROBE_OK
    assert lines[0].startswith("2026-12-03 UTC: 100 landing attempts, 100 merged;")


def test_the_p90_is_the_nearest_rank_and_0_for_a_day_that_merged_nothing():
    assert queue_wait.p90(range(10, 0, -1)) == 9
    assert queue_wait.p90(()) == 0

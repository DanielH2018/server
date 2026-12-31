"""The freshness report: which DAGs missed yesterday, what it pings, and which DAGs it covers."""

import re
import urllib.request
from datetime import date
from pathlib import Path

import pytest
from dags.homelab_warehouse import freshness as fr

TODAY = date(2026, 11, 21)
YESTERDAY = date(2026, 11, 20)
DAGS = Path(__file__).parents[1] / "files/dags"


def test_a_dag_that_passed_yesterday_is_fresh_and_one_that_did_not_is_named():
    newest = {
        "prom_series_rollup": YESTERDAY,
        "claude_usage_rollup": date(2026, 11, 17),
    }

    stale = fr.stale_dags(
        newest, TODAY, ["prom_series_rollup", "claude_usage_rollup", "dns_daily_rollup"]
    )

    assert stale == [
        "claude_usage_rollup: newest passed day 2026-11-17",
        "dns_daily_rollup: newest passed day none",
    ]


def test_a_fresh_warehouse_pings_success_and_a_stale_one_pings_fail():
    sent = []

    def opener(request: urllib.request.Request, timeout):
        sent.append((request.full_url, request.get_method(), request.data))
        return open("/dev/null", "rb")

    fr.ping("k3y", [], opener=opener)
    fr.ping("k3y", ["claude_usage_rollup: newest passed day none"], opener=opener)

    assert sent == [
        (
            "https://hc-ping.com/k3y/airflow-warehouse-fresh",
            "POST",
            b"every warehouse DAG passed yesterday",
        ),
        (
            "https://hc-ping.com/k3y/airflow-warehouse-fresh/fail",
            "POST",
            b"claude_usage_rollup: newest passed day none",
        ),
    ]


def test_a_stale_warehouse_pages_on_the_last_try_only():
    sent = []

    def opener(request: urllib.request.Request, timeout):
        sent.append(request.full_url)
        return open("/dev/null", "rb")

    def attempt(number: int, stale: list[str]) -> None:
        fr.report("k3y", stale, try_number=number, max_tries=3, opener=opener)

    for number in (1, 2, 3):
        with pytest.raises(fr.WarehouseStale, match="claude_usage_rollup"):
            attempt(number, ["claude_usage_rollup: newest passed day none"])
    assert sent == []

    attempt(4, ["claude_usage_rollup: newest passed day none"])
    attempt(2, [])

    check = "https://hc-ping.com/k3y/airflow-warehouse-fresh"
    assert sent == [f"{check}/fail", check]


def test_only_the_shared_job_schedules_a_daily_interval():
    """A DAG file that builds this timetable itself is a hand-written copy of `daily_rollup`."""
    # fact: k8s/roles/airflow/CLAUDE.md#Every DAG follows these rules
    builders = {
        path.name
        for path in DAGS.rglob("*.py")
        if "CronDataIntervalTimetable(" in path.read_text()
    }

    assert builders == {"airflow_dag.py"}


def test_every_dag_that_records_its_check_is_watched():
    # fact: k8s/roles/airflow/CLAUDE.md#Read a task's state from Airflow and its log from Loki
    recording = {
        dag_id
        for path in DAGS.glob("*.py")
        if re.search(r"\b(?:check_day|daily_rollup)\(", path.read_text())
        for dag_id in re.findall(
            r'(?:dag_id=|daily_rollup\(\s*)"([a-z_]+)"', path.read_text()
        )
    }

    assert {"prom_series_rollup", "github_daily_rollup"} <= recording
    assert recording == set(fr.WAREHOUSE_DAGS)

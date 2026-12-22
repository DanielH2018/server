"""Daily SMART readings per disk, from Scrutiny.

One run per UTC day. `load` replaces the day's rows in `smart.attribute_daily` with the last
reading Scrutiny holds for each active device that day; `check` reads them back and fails the
run on a recent day missing a device or a temperature out of bounds. The catchup from
2026-07-01 loads whichever older days Scrutiny's downsampled history still holds.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone

from homelab_warehouse import smart_history as sh
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import DayNotHeld, TableRows


def rows(day: date) -> TableRows:
    if not sh.is_complete(day, datetime.now(timezone.utc)):
        raise DayNotHeld("the day has not ended")
    devices = sh.active_devices(sh.fetch_summary())
    details = {wwn: sh.fetch_details(wwn) for wwn in devices}
    return {sh.SMART_TABLE: sh.smart_rows(day, devices, details)}


def problems(day: date, readings: Sequence[Mapping]) -> list[str]:
    devices = sh.active_devices(sh.fetch_summary())
    return sh.quality_problems(day, readings, devices, datetime.now(timezone.utc))


daily_rollup(
    "smart_daily_rollup",
    cron="15 1 * * *",
    start=date(2026, 7, 1),
    tag="smart",
    tables={sh.SMART_TABLE: sh.SMART_COLUMNS},
    ddl=sh.DDL,
    rows_of=rows,
    problems_of=problems,
)

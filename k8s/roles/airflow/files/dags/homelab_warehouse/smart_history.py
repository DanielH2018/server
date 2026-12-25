"""Roll each drive's SMART readings for a day into `smart.attribute_daily`, and check them.

A day's row per drive and attribute is the reading in force as the day starts, 00:00 UTC, so
the "Disk data written per day" panel gets a day's writes as the next row minus this one. When
no exporter ran at midnight, it is the first reading taken later that day.

Rows are long-form, one per attribute, because NVMe and ATA drives report different attribute
sets. A drive is keyed by `wwn`, which holds its serial number in lower case, because the device
name repeats across hosts.

`smartctl-exporter` runs `smartctl` every 15 minutes and serves the last reading in between, so
a midnight reading can be 15 minutes old.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    require_exporter_day(day)
    window = held_window(day)
    rows = smart_rows(window, fetch_range(PROM_URL, READINGS_QUERY, window, step_s=STEP_S))
"""

from collections.abc import Mapping, Sequence
from datetime import date

from .prom_rollup import EXPECTED_HOSTS, DayWindow
from .warehouse import DayNotHeld

# The first UTC day the exporter covers whole. Prometheus holds earlier days, but not their
# drives' midnight readings, so loading one would replace rows taken from Scrutiny.
FIRST_DAY = date(2026, 12, 25)
STEP_S = 300
TEMP_BOUNDS_C = (0.0, 90.0)

SCHEMA = "smart"
SMART_TABLE = f"{SCHEMA}.attribute_daily"
SMART_COLUMNS = ("day", "wwn", "model", "attribute", "value")
DDL = (
    f"CREATE TABLE IF NOT EXISTS {SMART_TABLE} (day date NOT NULL, wwn text NOT NULL, "
    "model text NOT NULL, attribute text NOT NULL, value double precision NOT NULL, "
    "PRIMARY KEY (day, wwn, attribute))",
)

_CURRENT_TEMP = 'smartctl_device_temperature{job="smartctl",temperature_type="current"}'
# Each attribute's PromQL. A name or a unit changed here breaks the series of the days already
# loaded: an NVMe data unit is 512,000 bytes.
ATTRIBUTES = {
    "available_spare": 'smartctl_device_available_spare{job="smartctl"}',
    "critical_warning": 'smartctl_device_critical_warning{job="smartctl"}',
    "data_units_read": 'smartctl_device_bytes_read{job="smartctl"} / 512000',
    "data_units_written": 'smartctl_device_bytes_written{job="smartctl"} / 512000',
    "media_errors": 'smartctl_device_media_errors{job="smartctl"}',
    "num_err_log_entries": 'smartctl_device_num_err_log_entries{job="smartctl"}',
    "percentage_used": 'smartctl_device_percentage_used{job="smartctl"}',
    "power_cycles": 'smartctl_device_power_cycle_count{job="smartctl"}',
    "power_on_hours": 'smartctl_device_power_on_seconds{job="smartctl"} / 3600',
    "temp": _CURRENT_TEMP,
    "temperature": _CURRENT_TEMP,
}
# Every attribute in one query, each series carrying its `attribute`, serial number and model.
READINGS_QUERY = (
    "("
    + " or ".join(
        f'label_replace({query}, "attribute", "{name}", "", "")'
        for name, query in ATTRIBUTES.items()
    )
    + ") * on (instance, device) group_left (serial_number, model_name) "
    'smartctl_device{job="smartctl"}'
)


def require_exporter_day(day: date) -> None:
    """Refuse a day before `smartctl-exporter` read the drives.

    Raises:
      DayNotHeld: `day` is before `FIRST_DAY`.
    """
    if day < FIRST_DAY:
        raise DayNotHeld(f"smartctl-exporter has read the drives since {FIRST_DAY}")


def smart_rows(window: DayWindow, result: Sequence[Mapping]) -> list[tuple]:
    """One `attribute_daily` row per drive and attribute: its first reading in `window`.

    Args:
      window: The day.
      result: `READINGS_QUERY`'s range result over the day.

    Raises:
      RuntimeError: A host in `EXPECTED_HOSTS` has no reading. The load then keeps the rows the
        day already holds.
    """
    first = {}
    hosts = set()
    for series in result:
        labels = series["metric"]
        held = [
            (int(float(at)), float(value))
            for at, value in series["values"]
            if window.start <= int(float(at)) <= window.end
        ]
        if not held:
            continue
        hosts.add(labels["instance"])
        key = (labels["serial_number"].lower(), labels["attribute"])
        at, value = min(held)
        # A drive moved to the other host that day gives a second series.
        if key not in first or at < first[key][0]:
            first[key] = (at, labels["model_name"], value)
    if missing := EXPECTED_HOSTS - hosts:
        raise RuntimeError(
            f"{window.day}: no drive reading from {', '.join(sorted(missing))}"
        )
    return [
        (window.day, wwn, model, attribute, value)
        for (wwn, attribute), (_, model, value) in sorted(first.items())
    ]


def quality_problems(day: date, rows: Sequence[Mapping]) -> list[str]:
    """Every reason the day's `attribute_daily` rows are not trustworthy; empty when they are."""
    problems = []
    held: dict[str, set[str]] = {}
    for row in rows:
        held.setdefault(row["wwn"], set()).add(row["attribute"])
    if len(held) < len(EXPECTED_HOSTS):
        problems.append(
            f"{day}: readings for {len(held)} drives, not {len(EXPECTED_HOSTS)}"
        )
    problems += [
        f"{day}: {wwn} has no {attribute}"
        for wwn, attributes in sorted(held.items())
        for attribute in sorted(ATTRIBUTES.keys() - attributes)
    ]
    low, high = TEMP_BOUNDS_C
    for row in rows:
        if row["attribute"] == "temp" and not low <= row["value"] <= high:
            problems.append(f"{day}: {row['wwn']} read {row['value']} C")
    return problems

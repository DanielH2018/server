"""Roll one day of Prometheus series up into `prom.series_daily`.

Each `Rollup` names one warehouse metric: the PromQL that yields it, the labels that key its
rows, and what the day's `check` holds its rows to. Every metric lands in the one long table,
one row per (day, metric, key), so a new metric is a new `ROLLUPS` entry and no new DDL.

A Home Assistant sensor's row also holds `unavailable_s`: the time Prometheus scraped Home
Assistant and the sensor was not `hass_entity_available`. It counts a sensor that dropped off
and a Home Assistant that was down, and not the time Prometheus itself missed. A sensor that
was never available holds a row with that time and no value. A sensor Home Assistant exports
nothing for, or one that is available with no value, holds no row, which fails the day.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    window = DayWindow.for_day(day)
    rows = day_rows(window, lambda query: fetch_range(PROM_URL, query, window))
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from .prom_rollup import (
    EXPECTED_HOSTS,
    STEP_S,
    DayWindow,
    day_stats,
    max_gap_s,
    window_points,
)

log = logging.getLogger(__name__)

SCHEMA = "prom"
SERIES_TABLE = f"{SCHEMA}.series_daily"
SERIES_COLUMNS = (
    "day",
    "metric",
    "key",
    "min",
    "avg",
    "max",
    "p95",
    "samples",
    "max_gap_s",
    "unavailable_s",
)
NODE_HOSTS = EXPECTED_HOSTS | {"daniel-pi0"}
GPU_HOSTS = frozenset({"daniel-box"})
EXPECTED_UPS = frozenset({"nut-exporter.homelab.svc:9199"})
# A gap this long means the source or the scrape was down for a real part of the day.
MAX_GAP_S = 3600
# temp1 is the package sensor on both chips: coretemp on daniel-server, k10temp on daniel-box.
CPU_TEMP_QUERY = (
    'max by (instance) (node_hwmon_temp_celsius{chip=~"platform_coretemp_0|'
    'pci0000:00_0000:00:18_3",sensor="temp1"})'
)


@dataclass(frozen=True)
class Rollup:
    """One warehouse metric: how to read it, how to key it, and what its day must hold.

    Attributes:
      metric: The value of the `metric` column.
      query: PromQL whose series are the metric's keys.
      key_labels: The labels joined with `/` into the `key` column.
      expected: The keys every day must carry. A gap of `MAX_GAP_S` or longer in one is
        logged, not failed, because the source's own alert covers the outage. None checks
        only `min_rows`.
      min_rows: The fewest rows a day may hold.
      bounds: The range every sample must fall in, inclusive.
      entities: The Home Assistant entities a sensor metric holds, whose rows also record
        `unavailable_s`. Empty for every other metric.
    """

    metric: str
    query: str
    bounds: tuple[float, float]
    key_labels: tuple[str, ...] = ("instance",)
    expected: frozenset[str] | None = None
    min_rows: int = 1
    entities: tuple[str, ...] = ()


def _sensors(
    metric: str,
    series: str,
    bounds: tuple[float, float],
    *entities: str,
    scale: str = "",
) -> Rollup:
    """One metric over Home Assistant sensors, read from the series `series`, keyed by entity.

    `scale` is PromQL arithmetic applied to each value, such as a unit conversion. Every
    entity is expected: one that was offline still holds a row, so a missing one means Home
    Assistant no longer exports it, or exports no value for it.
    """
    return Rollup(
        metric,
        f'max by (entity) ({series}{{entity=~"{"|".join(entities)}"}}){scale}',
        bounds=bounds,
        key_labels=("entity",),
        expected=frozenset(entities),
        entities=entities,
    )


ROLLUPS = (
    Rollup(
        "node_load5",
        "max by (instance) (node_load5)",
        bounds=(0.0, 256.0),
        expected=NODE_HOSTS,
    ),
    Rollup(
        "node_mem_used_pct",
        "max by (instance) (100 * (1 - node_memory_MemAvailable_bytes"
        " / node_memory_MemTotal_bytes))",
        bounds=(0.0, 100.0),
        expected=NODE_HOSTS,
    ),
    # node-exporter's drm collector reads amdgpu cards alone, and daniel-box has the only one.
    Rollup(
        "gpu_busy_pct",
        "max by (instance) (node_drm_gpu_busy_percent)",
        bounds=(0.0, 100.0),
        expected=GPU_HOSTS,
    ),
    Rollup(
        "cpu_temp_c",
        CPU_TEMP_QUERY,
        bounds=(5.0, 110.0),
        expected=EXPECTED_HOSTS,
    ),
    # The day's energy in kWh is this row's avg * 24 / 1000. The bound leaves room above the
    # UPS's 900 W, so a short overload does not fail the day.
    Rollup(
        "ups_load_w",
        "max by (instance) (network_ups_tools_ups_load"
        " * network_ups_tools_ups_realpower_nominal) / 100",
        bounds=(0.0, 2000.0),
        expected=EXPECTED_UPS,
    ),
    Rollup(
        "ups_battery_charge_pct",
        "max by (instance) (network_ups_tools_battery_charge)",
        bounds=(0.0, 100.0),
        expected=EXPECTED_UPS,
    ),
    Rollup(
        "ups_battery_runtime_s",
        "max by (instance) (network_ups_tools_battery_runtime)",
        bounds=(0.0, 86400.0),
        expected=EXPECTED_UPS,
    ),
    # kubelet reports only claims a running pod mounts, so gaps are legitimate: no expected keys,
    # count floor.
    Rollup(
        "volume_used_bytes",
        "max by (namespace, persistentvolumeclaim) (kubelet_volume_stats_used_bytes)",
        bounds=(0.0, 2.0**50),
        key_labels=("namespace", "persistentvolumeclaim"),
        min_rows=20,
    ),
    Rollup(
        "volume_used_pct",
        "max by (namespace, persistentvolumeclaim) (100 * kubelet_volume_stats_used_bytes"
        " / kubelet_volume_stats_capacity_bytes)",
        bounds=(0.0, 100.0),
        key_labels=("namespace", "persistentvolumeclaim"),
        min_rows=20,
    ),
    # The exporter serves the last test's result, so a row weighs each result by how long it
    # stood. A day with the speed-test app down holds no row, so no row is required.
    Rollup(
        "speed_download_bps",
        "max by (server_id) (speedtest_tracker_download_bits)",
        bounds=(0.0, 1e11),
        key_labels=("server_id",),
        min_rows=0,
    ),
    Rollup(
        "speed_upload_bps",
        "max by (server_id) (speedtest_tracker_upload_bits)",
        bounds=(0.0, 1e11),
        key_labels=("server_id",),
        min_rows=0,
    ),
    Rollup(
        "speed_ping_ms",
        "max by (server_id) (speedtest_tracker_ping_ms)",
        bounds=(0.0, 10_000.0),
        key_labels=("server_id",),
        min_rows=0,
    ),
    # Prometheus holds Celsius; the history is in Fahrenheit.
    _sensors(
        "temperature_f",
        "hass_sensor_temperature_celsius",
        (30.0, 110.0),
        "sensor.bedroom_airgradient_one_temperature",
        "sensor.aqara_fp300_temperature",
        scale=" * 1.8 + 32",
    ),
    _sensors(
        "humidity_pct",
        "hass_sensor_humidity_percent",
        (0.0, 100.0),
        "sensor.bedroom_airgradient_one_humidity",
        "sensor.aqara_fp300_humidity",
    ),
    _sensors(
        "co2_ppm",
        "hass_sensor_carbon_dioxide_ppm",
        (300.0, 10000.0),
        "sensor.bedroom_airgradient_one_carbon_dioxide",
    ),
    _sensors(
        "pm2_5_ugm3",
        "hass_sensor_pm25_u0xb5g_per_mu0xb3",
        (0.0, 1000.0),
        "sensor.bedroom_airgradient_one_pm2_5",
        "sensor.outdoor_pm2_5",
    ),
    _sensors(
        "voc_index",
        "hass_sensor_state",
        (0.0, 500.0),
        "sensor.bedroom_airgradient_one_voc_index",
    ),
    _sensors(
        "illuminance_lx",
        "hass_sensor_illuminance_lx",
        (0.0, 100000.0),
        "sensor.aqara_fp300_illuminance",
    ),
    _sensors(
        "power_w",
        "hass_sensor_power_w",
        (0.0, 3000.0),
        "sensor.air_purifier_power",
        "sensor.airgradient_lamp_power",
        "sensor.behind_bed_power",
        "sensor.desk_surge_protector_strip_power",
    ),
    # A plug's cumulative counter. A day's kWh is its `max` less the day before's.
    _sensors(
        "energy_kwh",
        "hass_sensor_energy_kwh",
        (0.0, 1_000_000.0),
        "sensor.air_purifier_energy",
        "sensor.airgradient_lamp_energy",
        "sensor.behind_bed_energy",
        "sensor.desk_surge_protector_strip_energy",
    ),
)

# Whether Home Assistant was scraped, and whether each sensor was available when it was.
HA_UP_QUERY = 'up{job="home-assistant"}'
HA_AVAILABLE_QUERY = (
    'max by (entity) (hass_entity_available{entity=~"'
    + "|".join(entity for rollup in ROLLUPS for entity in rollup.entities)
    + '"})'
)

# History that also sits in older tables of its own, which each load copies into
# `SERIES_TABLE`. A row already there stays, and a column the old table lacks stays NULL.
# The CREATEs let a warehouse without them run the copy. `WHERE true` keeps sqlite, which
# the tests run it on, from reading `ON CONFLICT` as a join.
OLD_UPS_TABLE = f"{SCHEMA}.ups_energy_daily"
OLD_TEMP_TABLE = f"{SCHEMA}.cpu_temp_daily"
OLD_SENSOR_TABLE = "ha.sensor_daily"


def _copy_sensors(rollup: Rollup) -> str:
    entities = ", ".join(f"'{entity}'" for entity in rollup.entities)
    return (
        f'INSERT INTO {SERIES_TABLE} (day, metric, key, "min", avg, "max", unavailable_s) '
        f'SELECT day, \'{rollup.metric}\', entity_id, "min", avg, "max", unavailable_s '
        f"FROM {OLD_SENSOR_TABLE} WHERE entity_id IN ({entities}) ON CONFLICT DO NOTHING"
    )


HISTORY_DDL = (
    f"CREATE TABLE IF NOT EXISTS {OLD_UPS_TABLE} (day date NOT NULL, ups text NOT NULL, "
    "kwh double precision NOT NULL, avg_load_pct double precision NOT NULL, "
    "nominal_w double precision NOT NULL, samples integer NOT NULL, "
    "max_gap_s integer NOT NULL, PRIMARY KEY (day, ups))",
    f"CREATE TABLE IF NOT EXISTS {OLD_TEMP_TABLE} (day date NOT NULL, host text NOT NULL, "
    "min_c double precision NOT NULL, max_c double precision NOT NULL, "
    "p95_c double precision NOT NULL, samples integer NOT NULL, "
    "max_gap_s integer NOT NULL, PRIMARY KEY (day, host))",
    "CREATE SCHEMA IF NOT EXISTS ha",
    f"CREATE TABLE IF NOT EXISTS {OLD_SENSOR_TABLE} (day date NOT NULL, "
    "entity_id text NOT NULL, kind text NOT NULL, "
    '"min" double precision NOT NULL, avg double precision NOT NULL, '
    '"max" double precision NOT NULL, increase double precision, '
    "changes integer NOT NULL, unavailable_s integer NOT NULL, "
    "PRIMARY KEY (day, entity_id))",
    f'INSERT INTO {SERIES_TABLE} (day, metric, key, "min", "max", p95, samples, max_gap_s) '
    "SELECT day, 'cpu_temp_c', host, min_c, max_c, p95_c, samples, max_gap_s "
    f"FROM {OLD_TEMP_TABLE} WHERE true ON CONFLICT DO NOTHING",
    # The mean power over the day, so that avg * 24 / 1000 gives the stored kWh back.
    f"INSERT INTO {SERIES_TABLE} (day, metric, key, avg, samples, max_gap_s) "
    "SELECT day, 'ups_load_w', ups, kwh * 1000 / 24, samples, max_gap_s "
    f"FROM {OLD_UPS_TABLE} WHERE true ON CONFLICT DO NOTHING",
    *(_copy_sensors(rollup) for rollup in ROLLUPS if rollup.entities),
)
SERIES_DDL = (
    f"CREATE TABLE IF NOT EXISTS {SERIES_TABLE} (day date NOT NULL, metric text NOT NULL, "
    'key text NOT NULL, "min" double precision, avg double precision, '
    '"max" double precision, p95 double precision, samples integer, max_gap_s integer, '
    "unavailable_s integer, PRIMARY KEY (day, metric, key))",
    # An existing table takes the shape above, which the copied rows need.
    f'ALTER TABLE {SERIES_TABLE} ALTER COLUMN "min" DROP NOT NULL, '
    'ALTER COLUMN avg DROP NOT NULL, ALTER COLUMN "max" DROP NOT NULL, '
    "ALTER COLUMN p95 DROP NOT NULL, ALTER COLUMN samples DROP NOT NULL, "
    "ALTER COLUMN max_gap_s DROP NOT NULL, ADD COLUMN IF NOT EXISTS unavailable_s integer",
    *HISTORY_DDL,
)


def series_rows(
    rollup: Rollup,
    window: DayWindow,
    result: list[dict],
    up: Sequence[dict] = (),
    available: Sequence[dict] = (),
) -> list[tuple]:
    """One `series_daily` row per series in `result`, keyed by `rollup.key_labels`.

    Args:
      rollup: The metric.
      window: The day.
      result: `rollup.query`'s range result.
      up: `HA_UP_QUERY`'s range result, read for a sensor metric alone.
      available: `HA_AVAILABLE_QUERY`'s, likewise. A sensor that was never available gets a
        row holding its `unavailable_s` and no value.
    """
    rows = {}
    for series in result:
        stats = day_stats(series, window)
        if stats is None:
            continue
        key = "/".join(series["metric"].get(label, "") for label in rollup.key_labels)
        rows[key] = [
            window.day,
            rollup.metric,
            key,
            stats.min,
            stats.avg,
            stats.max,
            stats.p95,
            stats.samples,
            stats.max_gap_s,
            None,
        ]
    scraped = {t for series in up for t in window_points(series, window)}
    for series in available if scraped else ():
        entity = series["metric"].get("entity", "")
        if entity not in rollup.entities:
            continue
        points = window_points(series, window)
        on = {t for t, value in points.items() if value == 1} & scraped
        unavailable_s = len(scraped - on) * STEP_S
        if entity in rows:
            rows[entity][-1] = unavailable_s
        elif not on:
            no_values = [None] * 4
            rows[entity] = [
                window.day,
                rollup.metric,
                entity,
                *no_values,
                0,
                max_gap_s((), window),
                unavailable_s,
            ]
    return [tuple(row) for row in rows.values()]


def day_rows(window: DayWindow, fetch: Callable[[str], list[dict]]) -> list[tuple]:
    """Every `series_daily` row for the day, reading each query's range result through `fetch`."""
    up, available = fetch(HA_UP_QUERY), fetch(HA_AVAILABLE_QUERY)
    return [
        row
        for rollup in ROLLUPS
        for row in series_rows(rollup, window, fetch(rollup.query), up, available)
    ]


def series_problems(
    day: date, rows: Sequence[Mapping], rollups: Sequence[Rollup] = ROLLUPS
) -> list[str]:
    """Every reason the day's `series_daily` rows are not trustworthy; empty when they are.

    Args:
      day: The day checked.
      rows: The day's rows, read back from the warehouse.
      rollups: The metrics the day must hold.
    """
    problems = []
    for rollup in rollups:
        mine = [row for row in rows if row["metric"] == rollup.metric]
        name = rollup.metric
        if rollup.expected is not None:
            missing = rollup.expected - {row["key"] for row in mine}
            problems += [
                f"{day}: {name} has no row for {key}" for key in sorted(missing)
            ]
        elif len(mine) < rollup.min_rows:
            problems.append(
                f"{day}: {name} has {len(mine)} rows, fewer than {rollup.min_rows}"
            )
        low, high = rollup.bounds
        for row in mine:
            if rollup.entities and row["unavailable_s"] is None:
                problems.append(
                    f"{day}: {name} {row['key']} has no offline time, because Prometheus "
                    "holds no `up` sample for Home Assistant"
                )
            gap = row["max_gap_s"] or 0
            if row["key"] in (rollup.expected or ()) and gap >= MAX_GAP_S:
                log.warning(
                    "%s: %s %s has a %d-minute gap",
                    day,
                    name,
                    row["key"],
                    gap // 60,
                )
            # A sensor offline all day, and a row copied from the older UPS table, hold no
            # min or max.
            if row["min"] is not None and not low <= row["min"] <= row["max"] <= high:
                problems.append(
                    f"{day}: {name} {row['key']} {row['min']}-{row['max']} "
                    f"outside [{low}, {high}]"
                )
    return problems

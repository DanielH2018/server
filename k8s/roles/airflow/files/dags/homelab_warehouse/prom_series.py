"""Roll one day of Prometheus series up into `prom.series_daily`.

Each `Rollup` names one warehouse metric: the PromQL that yields it, the labels that key its
rows, and what the day's `check` holds its rows to. Every metric lands in the one long table,
one row per (day, metric, key), so a new metric is a new `ROLLUPS` entry and no new DDL.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    window = DayWindow.for_day(day)
    rows = [row for r in ROLLUPS for row in series_rows(r, window, fetch_range(PROM_URL, r.query, window))]
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from .prom_rollup import EXPECTED_HOSTS, DayWindow, day_stats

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
)
# The CPU temperature and UPS energy history also sits in two tables of its own, which each
# load copies into `SERIES_TABLE`. A row already there stays, and a column the old table lacks
# stays NULL. The CREATE lets a warehouse without them run the copy. `WHERE true` keeps sqlite,
# which the tests run it on, from reading `ON CONFLICT` as a join.
OLD_UPS_TABLE = f"{SCHEMA}.ups_energy_daily"
OLD_TEMP_TABLE = f"{SCHEMA}.cpu_temp_daily"
HISTORY_DDL = (
    f"CREATE TABLE IF NOT EXISTS {OLD_UPS_TABLE} (day date NOT NULL, ups text NOT NULL, "
    "kwh double precision NOT NULL, avg_load_pct double precision NOT NULL, "
    "nominal_w double precision NOT NULL, samples integer NOT NULL, "
    "max_gap_s integer NOT NULL, PRIMARY KEY (day, ups))",
    f"CREATE TABLE IF NOT EXISTS {OLD_TEMP_TABLE} (day date NOT NULL, host text NOT NULL, "
    "min_c double precision NOT NULL, max_c double precision NOT NULL, "
    "p95_c double precision NOT NULL, samples integer NOT NULL, "
    "max_gap_s integer NOT NULL, PRIMARY KEY (day, host))",
    f'INSERT INTO {SERIES_TABLE} (day, metric, key, "min", "max", p95, samples, max_gap_s) '
    "SELECT day, 'cpu_temp_c', host, min_c, max_c, p95_c, samples, max_gap_s "
    f"FROM {OLD_TEMP_TABLE} WHERE true ON CONFLICT DO NOTHING",
    # The mean power over the day, so that avg * 24 / 1000 gives the stored kWh back.
    f"INSERT INTO {SERIES_TABLE} (day, metric, key, avg, samples, max_gap_s) "
    "SELECT day, 'ups_load_w', ups, kwh * 1000 / 24, samples, max_gap_s "
    f"FROM {OLD_UPS_TABLE} WHERE true ON CONFLICT DO NOTHING",
)
SERIES_DDL = (
    f"CREATE TABLE IF NOT EXISTS {SERIES_TABLE} (day date NOT NULL, metric text NOT NULL, "
    'key text NOT NULL, "min" double precision, avg double precision, '
    '"max" double precision, p95 double precision, '
    "samples integer NOT NULL, max_gap_s integer NOT NULL, PRIMARY KEY (day, metric, key))",
    # A table created with these NOT NULL takes the copied rows only without them.
    f'ALTER TABLE {SERIES_TABLE} ALTER COLUMN "min" DROP NOT NULL, '
    'ALTER COLUMN avg DROP NOT NULL, ALTER COLUMN "max" DROP NOT NULL, '
    "ALTER COLUMN p95 DROP NOT NULL",
    *HISTORY_DDL,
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
    """

    metric: str
    query: str
    bounds: tuple[float, float]
    key_labels: tuple[str, ...] = ("instance",)
    expected: frozenset[str] | None = None
    min_rows: int = 1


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
)


def series_rows(rollup: Rollup, window: DayWindow, result: list[dict]) -> list[tuple]:
    """One `series_daily` row per series in `result`, keyed by `rollup.key_labels`."""
    rows = []
    for series in result:
        stats = day_stats(series, window)
        if stats is None:
            continue
        key = "/".join(series["metric"].get(label, "") for label in rollup.key_labels)
        rows.append(
            (
                window.day,
                rollup.metric,
                key,
                stats.min,
                stats.avg,
                stats.max,
                stats.p95,
                stats.samples,
                stats.max_gap_s,
            )
        )
    return rows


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
            if row["key"] in (rollup.expected or ()) and row["max_gap_s"] >= MAX_GAP_S:
                log.warning(
                    "%s: %s %s has a %d-minute gap",
                    day,
                    name,
                    row["key"],
                    row["max_gap_s"] // 60,
                )
            # A row copied from the older UPS table holds no min or max.
            if row["min"] is not None and not low <= row["min"] <= row["max"] <= high:
                problems.append(
                    f"{day}: {name} {row['key']} {row['min']}-{row['max']} "
                    f"outside [{low}, {high}]"
                )
    return problems

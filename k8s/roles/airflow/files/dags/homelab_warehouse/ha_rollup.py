"""Roll one day of Home Assistant sensor history up into `ha.sensor_daily`, and check it.

HA records a state when it changes, not on a clock, so each state holds from its
`last_changed` until the next one. A day's mean is weighted by how long each value held, and
the time a sensor spent `unavailable` or `unknown` replaces Prometheus' gap as the measure of
missing data. HA records nothing while it is off, so a stretch over `MAX_SILENCE_S` in which
no sensor changed is missing time for every sensor. A `total` sensor, such as a plug's
cumulative kWh, also yields the day's increase.

The recorder keeps `HA_KEEP_DAYS` days, so a day older than that is skipped, and a DAG
outage longer than that loses days for good.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    history = fetch_history(HA_URL, token, day, [s.entity_id for s in SENSORS])
    rows = sensor_rows(day, history)
"""

import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .prom_rollup import read_json

log = logging.getLogger(__name__)

HA_URL = "http://home-assistant.homelab.svc.cluster.local:8123"
# The recorder's purge_keep_days (k8s/roles/home-assistant/files/configuration.yaml).
HA_KEEP_DAYS = 7

SCHEMA = "ha"
SENSOR_TABLE = f"{SCHEMA}.sensor_daily"
SENSOR_COLUMNS = (
    "day",
    "entity_id",
    "kind",
    "min",
    "avg",
    "max",
    "increase",
    "changes",
    "unavailable_s",
)
DDL = (
    f"CREATE TABLE IF NOT EXISTS {SENSOR_TABLE} (day date NOT NULL, "
    "entity_id text NOT NULL, kind text NOT NULL, "
    '"min" double precision NOT NULL, avg double precision NOT NULL, '
    '"max" double precision NOT NULL, increase double precision, '
    "changes integer NOT NULL, unavailable_s integer NOT NULL, "
    "PRIMARY KEY (day, entity_id))",
)

# kube-router admits a new pod's traffic a few seconds after the pod starts (ADR 0009).


@dataclass(frozen=True)
class Sensor:
    """One HA sensor the warehouse keeps.

    Attributes:
      entity_id: The HA entity.
      bounds: The range every value must fall in, inclusive, in the entity's own unit.
      total: Whether the state is a cumulative counter, whose daily increase is kept.
      offline_detector: The HA detector that alerts when the sensor's device is offline. The
        check logs an outage of every sensor that shares it, instead of failing on it.
    """

    entity_id: str
    bounds: tuple[float, float]
    total: bool = False
    offline_detector: str | None = None


FAHRENHEIT = (30.0, 110.0)
PERCENT = (0.0, 100.0)
WATTS = (0.0, 3000.0)
KWH = (0.0, 1_000_000.0)

# The most a day may spend `unavailable` or `unknown` before the sensor counts as out.
MAX_UNAVAILABLE_S = 4 * 3600
# While HA records, the sensors together change far more often than this. A longer stretch is
# time HA did not record.
MAX_SILENCE_S = 30 * 60

AIRGRADIENT_OFFLINE = "binary_sensor.bedroom_airgradient_offline"
FP300_OFFLINE = "binary_sensor.bedroom_fp300_offline"

SENSORS = (
    Sensor(
        "sensor.bedroom_airgradient_one_temperature",
        FAHRENHEIT,
        offline_detector=AIRGRADIENT_OFFLINE,
    ),
    Sensor(
        "sensor.bedroom_airgradient_one_humidity",
        PERCENT,
        offline_detector=AIRGRADIENT_OFFLINE,
    ),
    Sensor(
        "sensor.bedroom_airgradient_one_carbon_dioxide",
        (300.0, 10000.0),
        offline_detector=AIRGRADIENT_OFFLINE,
    ),
    Sensor(
        "sensor.bedroom_airgradient_one_pm2_5",
        (0.0, 1000.0),
        offline_detector=AIRGRADIENT_OFFLINE,
    ),
    Sensor(
        "sensor.bedroom_airgradient_one_voc_index",
        (0.0, 500.0),
        offline_detector=AIRGRADIENT_OFFLINE,
    ),
    Sensor(
        "sensor.aqara_fp300_temperature", FAHRENHEIT, offline_detector=FP300_OFFLINE
    ),
    Sensor("sensor.aqara_fp300_humidity", PERCENT, offline_detector=FP300_OFFLINE),
    Sensor(
        "sensor.aqara_fp300_illuminance",
        (0.0, 100000.0),
        offline_detector=FP300_OFFLINE,
    ),
    Sensor("sensor.outdoor_pm2_5", (0.0, 1000.0)),
    Sensor("sensor.air_purifier_power", WATTS),
    Sensor("sensor.airgradient_lamp_power", WATTS),
    Sensor("sensor.behind_bed_power", WATTS),
    Sensor("sensor.desk_surge_protector_strip_power", WATTS),
    Sensor("sensor.air_purifier_energy", KWH, total=True),
    Sensor("sensor.airgradient_lamp_energy", KWH, total=True),
    Sensor("sensor.behind_bed_energy", KWH, total=True),
    Sensor("sensor.desk_surge_protector_strip_energy", KWH, total=True),
)

# A plug draws at most 3 kW, so no day adds more than 72 kWh.
MAX_DAILY_INCREASE_KWH = 72.0


def day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def in_backfill_window(day: date, now: datetime) -> bool:
    """Whether `day` is complete and the recorder still holds all of it."""
    start = day_start(day)
    return (
        now - timedelta(days=HA_KEEP_DAYS) < start and start + timedelta(days=1) <= now
    )


def history_url(base_url: str, day: date, entity_ids: Sequence[str]) -> str:
    """The `/api/history/period` URL for `entity_ids` over `day`, one list per entity."""
    start = day_start(day)
    params = urllib.parse.urlencode(
        {
            "end_time": (start + timedelta(days=1)).isoformat(),
            "filter_entity_id": ",".join(entity_ids),
            "minimal_response": "",
            "no_attributes": "",
        }
    )
    return f"{base_url}/api/history/period/{start.isoformat()}?{params}"


def fetch_history(
    base_url: str,
    token: str,
    day: date,
    entity_ids: Sequence[str],
    opener: Callable = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> list[list[dict]]:
    """HA's state history for `entity_ids` over `day`.

    Retries a refused connection as `prom_rollup.read_json` does.

    Raises:
      urllib.error.URLError: The connection failed on every attempt.
    """
    request = urllib.request.Request(
        history_url(base_url, day, entity_ids),
        headers={"Authorization": f"Bearer {token}"},
    )
    return read_json(request, opener, sleep, timeout=120)


def _number(state: str) -> float | None:
    try:
        return float(state)
    except ValueError:
        return None


def quiet_stretches(
    day: date, history: Sequence[Sequence[Mapping]]
) -> list[tuple[datetime, datetime]]:
    """Each stretch of `day` over `MAX_SILENCE_S` in which no entity in `history` changed.

    00:00 and 24:00 bound the first and last stretch.
    """
    start = day_start(day)
    end = start + timedelta(days=1)
    changes = sorted(
        min(max(datetime.fromisoformat(state["last_changed"]), start), end)
        for states in history
        for state in states
    )
    marks = [start, *changes, end]
    return [
        (since, until)
        for since, until in zip(marks, marks[1:], strict=False)
        if (until - since).total_seconds() > MAX_SILENCE_S
    ]


def sensor_row(
    sensor: Sensor,
    day: date,
    states: Sequence[Mapping],
    quiet: Sequence[tuple[datetime, datetime]] = (),
) -> tuple | None:
    """The day's `sensor_daily` row for one entity's history; None when no state was a number.

    Args:
      sensor: The entity's declaration.
      day: The day `states` covers.
      states: HA's history for the entity, oldest first. The first state holds from 00:00.
      quiet: The day's `quiet_stretches`. No state holds across one; that time counts as
        unavailable.
    """
    start = day_start(day)
    end = start + timedelta(days=1)
    held = []
    missing = timedelta()
    for index, state in enumerate(states):
        since = max(datetime.fromisoformat(state["last_changed"]), start)
        until = (
            datetime.fromisoformat(states[index + 1]["last_changed"])
            if index + 1 < len(states)
            else end
        )
        until = min(until, end)
        silent = sum(
            (max(min(until, b) - max(since, a), timedelta()) for a, b in quiet),
            timedelta(),
        )
        missing += silent
        held.append((_number(state["state"]), (until - since - silent).total_seconds()))
    numbers = [(value, seconds) for value, seconds in held if value is not None]
    if not numbers:
        return None
    weighted_s = sum(seconds for _, seconds in numbers)
    values = [value for value, _ in numbers]
    avg = (
        sum(value * seconds for value, seconds in numbers) / weighted_s
        if weighted_s
        else sum(values) / len(values)
    )
    increase = None
    if sensor.total:
        increase = 0.0
        for previous, current in zip(values, values[1:], strict=False):
            # A counter that drops was reset, and counts up again from zero.
            increase += current - previous if current >= previous else current
        increase = round(increase, 4)
    return (
        day,
        sensor.entity_id,
        "total" if sensor.total else "measurement",
        min(values),
        round(avg, 4),
        max(values),
        increase,
        len(states) - 1,
        round(
            missing.total_seconds()
            + sum(seconds for value, seconds in held if value is None)
        ),
    )


def sensor_rows(
    day: date, history: Sequence[Sequence[Mapping]], sensors: Sequence[Sensor] = SENSORS
) -> list[tuple]:
    """One row per declared sensor that `history` holds a number for."""
    by_entity = {states[0]["entity_id"]: states for states in history if states}
    quiet = quiet_stretches(day, history)
    rows = []
    for sensor in sensors:
        row = sensor_row(sensor, day, by_entity.get(sensor.entity_id, []), quiet)
        if row is not None:
            rows.append(row)
    return rows


def quality_problems(
    day: date, rows: Sequence[Mapping], sensors: Sequence[Sensor] = SENSORS
) -> list[str]:
    """Every reason the day's `sensor_daily` rows are not trustworthy; empty when they are.

    An outage of every sensor that shares an `offline_detector` is logged, not returned, because
    HA alerts on the device. The detector does not see one sensor out while its device still
    reports, so that fails the day. A broken import does too, because it also loses the
    sensors that have no detector.

    Args:
      day: The day checked.
      rows: The day's rows, read back from the warehouse.
      sensors: The sensors the day must hold.
    """
    by_entity = {row["entity_id"]: row for row in rows}
    outages = {}
    for sensor in sensors:
        row = by_entity.get(sensor.entity_id)
        name = sensor.entity_id
        if row is None:
            outages[name] = f"{day}: no row for {name}, so it was unavailable all day"
        elif row["unavailable_s"] > MAX_UNAVAILABLE_S:
            minutes = row["unavailable_s"] // 60
            outages[name] = f"{day}: {name} was unavailable for {minutes} minutes"
    reporting = {s.offline_detector for s in sensors if s.entity_id not in outages}
    problems = []
    for sensor in sensors:
        row = by_entity.get(sensor.entity_id)
        name = sensor.entity_id
        outage = outages.get(name)
        detector = sensor.offline_detector
        if outage and detector and detector not in reporting:
            log.warning("%s; %s covers its device", outage, detector)
        elif outage:
            problems.append(outage)
        if row is None:
            continue
        low, high = sensor.bounds
        if not low <= row["min"] <= row["max"] <= high:
            problems.append(
                f"{day}: {name} {row['min']}-{row['max']} outside [{low}, {high}]"
            )
        if sensor.total and not 0 <= row["increase"] <= MAX_DAILY_INCREASE_KWH:
            problems.append(
                f"{day}: {name} increased {row['increase']} kWh, outside "
                f"[0, {MAX_DAILY_INCREASE_KWH}]"
            )
    return problems

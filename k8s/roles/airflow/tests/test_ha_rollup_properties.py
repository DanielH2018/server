"""Properties of which outages `ha_rollup.quality_problems` fails a day on."""

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from dags.homelab_warehouse import ha_rollup as ha

DAY = date(2026, 11, 18)
NAMES = [sensor.entity_id for sensor in ha.SENSORS]
# The sensors of each device that Home Assistant has an offline alert for.
DEVICES = [
    {name for name in NAMES if name.startswith(prefix)}
    for prefix in ("sensor.bedroom_airgradient_one_", "sensor.aqara_fp300_")
]
FOUR_HOURS_S = 4 * 3600
# Seconds a sensor was unavailable; None is a sensor with no row.
OUTAGES = st.none() | st.integers(min_value=FOUR_HOURS_S + 1, max_value=86400)
SHORT = st.integers(min_value=0, max_value=FOUR_HOURS_S)


def failing(unavailable: dict[str, int | None]) -> set[str]:
    """The sensors the check fails on for a day in bounds with these outages."""
    rows = [
        {
            "entity_id": sensor.entity_id,
            "min": sensor.bounds[0],
            "max": sensor.bounds[0],
            "increase": 0.0 if sensor.total else None,
            "unavailable_s": seconds,
        }
        for sensor in ha.SENSORS
        if (seconds := unavailable[sensor.entity_id]) is not None
    ]
    problems = ha.quality_problems(DAY, rows)
    return {name for name in NAMES if any(name in problem for problem in problems)}


@given(
    st.data(),
    st.sets(st.sampled_from(NAMES)),
    st.lists(st.sampled_from(DEVICES)),
)
def test_an_outage_is_excused_only_when_its_whole_device_is_out(data, singles, devices):
    out = singles.union(*devices)
    unavailable = {name: data.draw(OUTAGES if name in out else SHORT) for name in NAMES}
    excused = set().union(*(device for device in DEVICES if device <= out))

    assert failing(unavailable) == out - excused


@given(st.sets(st.sampled_from(NAMES), min_size=len(NAMES) // 2 + 1))
def test_a_day_missing_most_sensors_fails(missing):
    assert failing({name: None if name in missing else 0 for name in NAMES})

"""Properties of the day `smart_history.smart_rows` files a Scrutiny reading under."""

from datetime import UTC, date, datetime, time, timedelta

from hypothesis import given
from hypothesis import strategies as st

from dags.homelab_warehouse import smart_history as sh

DAYS = st.dates(min_value=date(2000, 1, 1), max_value=date(2100, 1, 1))
TIMES = st.times().filter(lambda at: at != time())


def days_filed(stamp: datetime) -> list[date]:
    """Each day near `stamp` that a lone reading stamped then gives rows for."""
    reading = {
        "date": stamp.isoformat(),
        "temp": 40,
        "power_on_hours": 1,
        "attrs": {},
    }
    near = [stamp.date() + timedelta(days=offset) for offset in range(-2, 3)]
    return [
        day
        for day in near
        if sh.smart_rows(day, {"wwn": "model"}, {"wwn": {"smart_results": [reading]}})
    ]


@given(DAYS)
def test_a_midnight_stamp_files_under_only_the_day_that_ended(day):
    midnight = datetime.combine(day + timedelta(days=1), time(), UTC)

    assert days_filed(midnight) == [day]


@given(DAYS, TIMES)
def test_a_stamp_within_a_day_files_under_only_that_day(day, at):
    assert days_filed(datetime.combine(day, at, UTC)) == [day]

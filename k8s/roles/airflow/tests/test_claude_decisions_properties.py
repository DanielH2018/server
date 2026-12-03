"""Properties of `claude_decisions._ms` over stamps with and without a UTC offset."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from dags.homelab_warehouse import claude_decisions as cd

STAMPS = st.datetimes(
    min_value=datetime.fromisoformat("2000-01-01"),
    max_value=datetime.fromisoformat("2100-01-01"),
).map(lambda at: at.replace(microsecond=at.microsecond // 1000 * 1000))
OFFSETS = st.integers(min_value=-14 * 60, max_value=14 * 60).map(
    lambda minutes: timezone(timedelta(minutes=minutes))
)


@given(STAMPS.map(datetime.isoformat))
@example("2026-09-27T14:00:00")
def test_a_naive_stamp_is_refused(stamp):
    with pytest.raises(ValueError, match="no UTC offset"):
        cd._ms({"event_timestamp": stamp})


@given(STAMPS.map(datetime.date))
def test_a_bare_date_is_refused(day):
    with pytest.raises(ValueError, match="no UTC offset"):
        cd._ms({"event_timestamp": day.isoformat()})


@given(STAMPS, OFFSETS)
def test_a_stamp_with_an_offset_reads_as_its_utc_instant(at, offset):
    aware = at.replace(tzinfo=offset)
    expected = (aware - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)

    assert cd._ms({"event_timestamp": aware.isoformat()}) == expected

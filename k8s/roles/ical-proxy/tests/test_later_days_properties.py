"""Properties of the all-day event ical_proxy adds for a long timed event."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import icalendar
from hypothesis import given
from hypothesis import strategies as st

import ical_proxy as app

CENTRAL = ZoneInfo("America/Chicago")

# Whole seconds from 2020 to 2035.
starts = st.integers(min_value=1_577_836_800, max_value=2_051_222_400).map(
    lambda epoch: datetime.fromtimestamp(epoch, UTC)
)
durations = st.integers(min_value=1, max_value=10 * 24 * 3600).map(
    lambda seconds: timedelta(seconds=seconds)
)


@given(start=starts, duration=durations)
def test_a_long_event_shows_on_each_central_day_it_covers(start, duration):
    end = start + duration
    feed = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:u\r\n"
        f"DTSTART:{start:%Y%m%dT%H%M%SZ}\r\nDTEND:{end:%Y%m%dT%H%M%SZ}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    events = icalendar.Calendar.from_ical(app.process_ics(feed)).walk("VEVENT")

    hours = int(duration.total_seconds()) // 3600 + 1
    moments = [start + timedelta(hours=h) for h in range(hours)]
    moments = [m for m in moments if m < end] + [end - timedelta(seconds=1)]
    covered = {m.astimezone(CENTRAL).date() for m in moments}

    if duration < timedelta(hours=20) or len(covered) == 1:
        assert len(events) == 1
        return
    _, rest = events
    first_extra, after_last = rest.decoded("DTSTART"), rest.decoded("DTEND")
    extra = {
        first_extra + timedelta(days=d) for d in range((after_last - first_extra).days)
    }
    assert extra == covered - {start.astimezone(CENTRAL).date()}

"""Properties of `timer_slot.refusal` over generated slots and clock readings.

A clock step can start a timer's job at any instant, so the check permits a run for exactly the
minutes after the slot opens, whatever the week, and never on a clock NTP does not vouch for.

Run: uv run pytest hosts/lib/tests/host_lib/test_timer_slot_properties.py
"""

import datetime as dt

import pytest
from hypothesis import given
from hypothesis import strategies as st

from timer_slot import DAYS, LATE_MIN, Clock, Slot, parse_clock, parse_slot, refusal

WEEK_S = 7 * 86400
OPEN_S = (LATE_MIN + 1) * 60
# A Sunday, the day `Slot` numbers 0.
SUNDAY = dt.datetime(2026, 9, 20, tzinfo=dt.UTC)

slots = st.builds(
    Slot, weekday=st.integers(0, 6), minute_of_day=st.integers(0, 24 * 60 - 1)
)
# Half the draws land near the slot, on both sides of each edge.
offsets = st.one_of(st.integers(-120, OPEN_S + 120), st.integers(0, WEEK_S - 1))


def _clock(slot: Slot, week: int, offset_s: int, synchronized: bool) -> Clock:
    """The clock `offset_s` seconds after `slot` opens, `week` weeks after `SUNDAY`."""
    opens = SUNDAY + dt.timedelta(
        weeks=week, days=slot.weekday, minutes=slot.minute_of_day
    )
    return Clock(opens + dt.timedelta(seconds=offset_s), synchronized)


@given(slot=slots, week=st.integers(-60, 60), offset_s=offsets)
def test_a_run_is_permitted_for_exactly_the_minutes_after_the_slot(
    slot, week, offset_s
):
    permitted = refusal(slot, _clock(slot, week, offset_s, True)) is None
    assert permitted == (0 <= offset_s < OPEN_S)


@given(slot=slots, week=st.integers(-60, 60), offset_s=offsets)
def test_an_unsynchronized_clock_never_permits_a_run(slot, week, offset_s):
    assert refusal(slot, _clock(slot, week, offset_s, False)) is not None


@given(
    slot=slots,
    week=st.integers(-60, 60),
    offset_s=offsets,
    zone=st.sampled_from(["", " UTC"]),
)
def test_the_systemd_text_of_a_slot_and_a_clock_reads_back(slot, week, offset_s, zone):
    clock = _clock(slot, week, offset_s, True)
    at = f"{slot.minute_of_day // 60:02d}:{slot.minute_of_day % 60:02d}:00"
    schedule = f"OnCalendar={DAYS[slot.weekday]} *-*-* {at}{zone}"
    assert parse_slot(f"{{ {schedule} ; next_elapse=(null) }}\n") == slot
    stamp = f"{clock.now:%a %Y-%m-%d %H:%M:%S} UTC"
    assert parse_clock(f"NTPSynchronized=yes\nTimeUSec={stamp}\n") == clock


@pytest.mark.parametrize(
    "calendar",
    [
        "",
        "{ OnCalendar=*-*-* 07:30:00 UTC ; next_elapse=(null) }",
        "{ OnCalendar=Sun *-*-* 07:30:00 America/Chicago ; next_elapse=(null) }",
        "{ OnCalendar=Sun *-*-* 07:30:00 ; next_elapse=(null) }\n"
        "{ OnCalendar=Wed *-*-* 07:30:00 ; next_elapse=(null) }",
    ],
    ids=["none", "daily", "another-zone", "two"],
)
def test_a_schedule_that_is_not_one_weekly_utc_slot_raises(calendar):
    with pytest.raises(ValueError, match="schedule"):
        parse_slot(calendar)

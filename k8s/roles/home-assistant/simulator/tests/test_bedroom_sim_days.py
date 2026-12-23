"""The simulator's days: their JSON form, the random generator and the shrinker."""

import pytest
from bedroom.day import FAULTS, VOCABULARY, Day, Event, random_day
from bedroom.known import KNOWN
from bedroom.rules import RULES
from bedroom.shrink import shrink
from hypothesis import given
from hypothesis import strategies as st

SEEDS = st.integers(0, 10**9)


@given(SEEDS)
def test_a_day_survives_its_json_form(seed: int):
    day = random_day(seed)
    assert Day.from_json(day.to_json()) == day


@given(SEEDS)
def test_a_seed_always_gives_the_same_day(seed: int):
    assert random_day(seed) == random_day(seed)
    assert random_day(seed).events != random_day(seed + 1).events


@given(SEEDS)
def test_a_random_day_is_in_order_and_uses_only_the_vocabulary(seed: int):
    day = random_day(seed)
    times = [e.at for e in day.events]
    assert times == sorted(times)
    assert {e.do for e in day.events} <= VOCABULARY.keys()
    kinds = {name.split(":")[0] for name in FAULTS}
    assert {e.args[0].split(":")[0] for e in day.events if e.do == "fault"} <= kinds


@given(SEEDS)
def test_no_faults_means_no_fault_and_no_restart(seed: int):
    events = random_day(seed, faults=0).events
    assert not {e.do for e in events} & {"fault", "restart"}


def test_every_known_fault_names_a_rule():
    assert {fault.rule for fault in KNOWN} <= RULES.keys()


def test_shrinking_keeps_only_what_the_breach_needs():
    noise = [Event(float(at), "sky", (0.5,)) for at in range(0, 1200, 20)]
    needed = [Event(605.3, "go", ("room",)), Event(651.2, "dial", ("button_1",))]
    spare = Event(1000.0, "go", ("house",))
    events = tuple(sorted([*noise, *needed, spare], key=lambda e: e.at))

    def breaks(day: Day) -> float | None:
        """A dial turn after an arrival breaks the promise two minutes later."""
        came = [e.at for e in day.events if e.do == "go"]
        turned = [e.at for e in day.events if e.do == "dial"]
        return turned[0] + 2 if came and turned and came[0] <= turned[0] else None

    short = shrink(Day("2027-02-06 17:00", 1680.0, events), breaks)

    assert [e.do for e in short.events] == ["go", "dial"]
    assert short.minutes < 180
    assert all(e.at == round(e.at) for e in short.events)


def test_shrinking_refuses_a_day_that_keeps_the_promise():
    with pytest.raises(ValueError, match="keeps the promise"):
        shrink(Day("2027-02-06 17:00", 60.0, ()), lambda _: None)


def test_moving_the_start_leaves_the_alarm_at_its_own_time():
    alarm = Event(0.0, "alarms", (900.0,))
    day = Day("2027-02-06 17:00", 960.0, (alarm, Event(800.0, "sleep")))

    def breaks(candidate: Day) -> float | None:
        rings = [e.args[0] for e in candidate.events if e.do == "alarms"]
        return rings[0] if rings else None

    short = shrink(day, breaks)

    assert short.start != day.start
    rings_at = short.begins().timestamp() + short.events[0].args[0] * 60
    assert rings_at == day.begins().timestamp() + 900 * 60

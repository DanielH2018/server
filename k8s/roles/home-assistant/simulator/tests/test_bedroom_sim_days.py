"""The simulator's days: the random generator and the shrinker."""

from bedroom.day import FAULTS, VOCABULARY, Day, Event, random_day
from bedroom.shrink import shrink
from hypothesis import given
from hypothesis import strategies as st

SEEDS = st.integers(0, 10**9)


@given(SEEDS)
def test_a_random_day_is_in_order_and_uses_only_the_vocabulary(seed: int):
    day = random_day(seed)
    times = [e.at for e in day.events]
    assert times == sorted(times)
    assert {e.do for e in day.events} <= VOCABULARY.keys()
    kinds = {name.split(":")[0] for name in FAULTS}
    assert {e.args[0].split(":")[0] for e in day.events if e.do == "fault"} <= kinds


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

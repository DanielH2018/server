"""Properties of the host wait's schedule readers over generated `OnCalendar=` expressions.

`calendar_after` returns at most `count` fires, each after `after`, in ascending order.
`next_fire` returns a time after `now`, or None, and never raises on an expression it cannot
read, because the host wait names that fire in a `deferred` verdict's detail.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_schedule_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.host_schedule import calendar_after, next_fire
from deploy_tools.land_lib.host_wait import HostTarget
from lib.systemd_timer import DAY_S

_hour = st.integers(min_value=0, max_value=23)
_minute = st.integers(min_value=0, max_value=59)
_daily = st.one_of(
    st.builds(lambda h, m: f"*-*-* {h:02d}:{m:02d}:00", _hour, _minute),
    st.builds(lambda h, m: f"{h}:{m:02d}", _hour, _minute),
    st.builds(lambda h, s: f"*-*-* {h}..23/{s}:00", _hour, st.integers(1, 6)),
    st.just("*-*-* *:00/15"),
)
# Unix times from 2020 to 2040, whole seconds, so `after` often lands exactly on a fire.
_instant = st.integers(min_value=1_577_836_800, max_value=2_208_988_800).map(float)
_on_fire = st.builds(
    lambda day, h, m: float(day * DAY_S + h * 3600 + m * 60),
    st.integers(min_value=18_262, max_value=25_567),
    _hour,
    _minute,
)
_after = st.one_of(_instant, _on_fire)
_expression_chars = st.sampled_from(
    list("0123456789*-.,/: ") + ["*-*-*", "..", "\t", "x"]
)
_any_expression = st.one_of(
    st.text(), st.lists(_expression_chars, max_size=12).map("".join)
)


@given(st.lists(_daily, min_size=1, max_size=4), _after, st.integers(0, 50))
def test_calendar_after_returns_count_fires_after_the_instant_in_order(
    expressions, after, count
):
    fires = calendar_after(expressions, after, count)
    assert len(fires) == count
    assert all(f > after for f in fires)
    assert fires == sorted(set(fires))


@given(st.lists(st.one_of(_daily, _any_expression), max_size=4), _after)
def test_next_fire_is_after_now_or_none_and_never_raises(expressions, now):
    fire = next_fire(HostTarget("daniel-pi", triggers={"OnCalendar": expressions}), now)
    assert fire is None or fire > now

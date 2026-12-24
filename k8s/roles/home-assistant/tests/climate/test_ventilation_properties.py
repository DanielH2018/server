"""The open and close window advice agree, a smoke verdict names its pollutants, and a spell
ends only on complete readings.

Run: uv run pytest k8s/roles/home-assistant/tests/climate/test_ventilation_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st
from jinja_harness import render_macro

VENT = "ventilation.jinja"

temperatures = st.floats(-10, 110, allow_nan=False)
particulates = st.floats(0, 300, allow_nan=False)


@given(
    indoor=temperatures,
    outdoor=temperatures,
    indoor_pm=particulates,
    outdoor_pm=particulates,
    outdoor_pm10=particulates,
    stale=st.booleans(),
    pm_safe=st.floats(5, 60, allow_nan=False),
    pm10_safe=st.floats(20, 150, allow_nan=False),
)
def test_a_window_opened_on_advice_is_not_told_to_close(
    indoor, outdoor, indoor_pm, outdoor_pm, outdoor_pm10, stale, pm_safe, pm10_safe
):
    caps = {"outdoor_pm10": outdoor_pm10, "pm_safe": pm_safe, "pm10_safe": pm10_safe}
    opened = render_macro(
        VENT,
        "ventilation_advice",
        indoor,
        outdoor,
        indoor_pm,
        outdoor_pm,
        stale,
        **caps,
    )
    closed = render_macro(
        VENT, "close_window_advice", indoor, outdoor, outdoor_pm, False, **caps
    )
    assert opened == "none" or closed == "none", f"advised {opened}, then {closed}"


@given(pm2_5=particulates, pm10=particulates)
def test_the_smoke_verdict_names_exactly_the_pollutants_over_their_caps(pm2_5, pm10):
    named = render_macro(VENT, "outdoor_pm_over", pm2_5, pm10)
    verdict = render_macro(VENT, "close_window_advice", 72, 65, pm2_5, False, pm10)
    assert (verdict == "smoke") is (named != "")
    assert ("PM2.5" in named) is (pm2_5 > 25)
    assert ("PM10" in named) is (pm10 > 50)


readings = st.fixed_dictionaries(
    {
        "indoor_temp": st.sampled_from([70, 79, 82, "unavailable"]),
        "outdoor_temp": st.sampled_from([40, 65, 77, None]),
        "outdoor_pm": st.sampled_from([5, 25, 26, "unknown"]),
        "outdoor_pm10": st.sampled_from([10, 51, "unavailable"]),
        "air_stale": st.booleans(),
    }
)


@given(st.lists(st.tuples(readings, st.booleans()), max_size=30))
def test_a_spell_ends_only_on_complete_readings_that_advise_nothing(day):
    on = False
    for reading, can_open in day:
        was = on
        now = {**reading, "can_open": can_open, "held": was}
        on = render_macro(VENT, "open_window_spell", **now) == "True"
        if {"unavailable", "unknown", None} & set(reading.values()):
            assert on is was
        elif render_macro(VENT, "ventilation_advice", indoor_pm=0, **reading) == "none":
            assert not on
        else:
            assert on is (was or can_open)

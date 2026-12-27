"""Unit tests for the ventilation advisor macro in custom_templates/ventilation.jinja."""

from jinja_harness import render_macro

VENT = "ventilation.jinja"


def _advice(indoor_temp, outdoor_temp, indoor_pm, outdoor_pm, air_stale):
    return render_macro(
        VENT,
        "ventilation_advice",
        indoor_temp,
        outdoor_temp,
        indoor_pm,
        outdoor_pm,
        air_stale,
    )


def test_safe_but_moderate_outdoor_ventilates_over_scrubbed_indoor():
    assert _advice(75, 65, 2, 18, True) == "stale"
    # ... and free-cooling advice (warm inside, cooler + safe outside).
    assert _advice(82, 70, 2, 18, False) == "cool"


def test_smoke_guard_blocks_when_outdoor_pm10_unsafe():
    assert _advice(75, 65, 8, 6, True) == "stale"  # baseline without PM10
    assert (
        render_macro(VENT, "ventilation_advice", 75, 65, 8, 6, True, outdoor_pm10=51)
        == "none"
    )


def test_free_cooling_needs_a_warm_room_and_air_5_degrees_cooler():
    assert _advice(82, 70, 8, 6, False) == "cool"
    assert _advice(80, 77, 8, 6, False) == "none"  # only 3°F cooler (< 5)
    assert _advice(77, 60, 8, 6, False) == "none"  # 77 not > comfort_hi 78


def test_comfort_band_edges_are_inclusive():
    assert _advice(75, 55, 8, 6, True) == "stale"  # lower edge
    assert _advice(75, 54, 8, 6, True) == "none"  # just past lower edge
    assert _advice(75, 78, 8, 6, True) == "stale"  # upper edge
    assert _advice(75, 79, 8, 6, True) == "none"  # just past upper edge


def test_pm_safe_boundary():
    # ip high so the "dirtier than indoor" guard doesn't mask the cap test.
    assert _advice(75, 65, 30, 25, True) == "stale"  # 25 is not > 25 (cap is strict >)
    assert _advice(75, 65, 30, 26, True) == "none"  # 26 > 25 cap


def _close(indoor_temp, outdoor_temp, outdoor_pm, raining, outdoor_pm10: int | str = 0):
    return render_macro(
        VENT,
        "close_window_advice",
        indoor_temp,
        outdoor_temp,
        outdoor_pm,
        raining,
        outdoor_pm10,
    )


def test_smoke_outranks_rain():
    # Both apply; the damage-class reason wins the message.
    assert _close(72, 62, 30, True) == "smoke"


def test_cold_needs_both_terms():
    # Cold outside but the room is still warm -> the window is doing its job, say nothing.
    assert _close(72, 40, 8, False) == "none"
    # Room has actually dropped below the indoor floor -> now it's cold.
    assert _close(67, 40, 8, False) == "cold"
    # Room is chilly but it's mild outside -> not the window's fault, say nothing.
    assert _close(67, 60, 8, False) == "none"


def test_rain_outranks_cold():
    assert _close(60, 40, 8, True) == "rain"

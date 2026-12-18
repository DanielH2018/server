"""Properties of `nfl_stats.seasons_to_load` and `nfl_stats.missing_seasons` over any store and day."""

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from dags.homelab_warehouse import nfl_stats as nfl

DAYS = st.dates(min_value=date(2000, 1, 1), max_value=date(2100, 12, 31))
LOADED = st.sets(st.integers(min_value=1990, max_value=2110))


@given(LOADED, DAYS)
def test_a_scheduled_run_loads_the_current_season_and_every_missing_past_one(
    loaded, today
):
    current = nfl.current_season(today)

    seasons = nfl.seasons_to_load([], loaded, today)

    missing = set(range(nfl.FIRST_SEASON, current)) - loaded
    assert seasons == [current, *sorted(missing, reverse=True)]


@given(LOADED, DAYS)
def test_the_drop_waits_until_the_store_holds_every_season_through_the_current_one(
    loaded, today
):
    every = set(range(nfl.FIRST_SEASON, nfl.current_season(today) + 1))

    missing = nfl.missing_seasons(loaded, today)

    assert missing == sorted(every - loaded)
    assert (missing == []) == every.issubset(loaded)


@given(DAYS)
def test_a_scheduled_run_on_an_empty_store_loads_every_season(today):
    current = nfl.current_season(today)

    seasons = nfl.seasons_to_load([], set(), today)

    assert set(seasons) == set(range(nfl.FIRST_SEASON, current + 1))
    assert len(seasons) == current - nfl.FIRST_SEASON + 1

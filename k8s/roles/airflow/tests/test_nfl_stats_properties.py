"""Properties of `nfl_stats.seasons_to_load` over any store contents and any day."""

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


@given(DAYS)
def test_a_scheduled_run_on_an_empty_store_loads_every_season(today):
    current = nfl.current_season(today)

    seasons = nfl.seasons_to_load([], set(), today)

    assert set(seasons) == set(range(nfl.FIRST_SEASON, current + 1))
    assert len(seasons) == current - nfl.FIRST_SEASON + 1

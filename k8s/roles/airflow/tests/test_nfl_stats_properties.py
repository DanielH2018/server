"""Properties of `nfl_stats.seasons_to_load` over any store contents and any day."""

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from dags.homelab_warehouse import nfl_stats as nfl

DAYS = st.dates(min_value=date(2000, 1, 1), max_value=date(2100, 12, 31))
LOADED = st.sets(st.integers(min_value=1990, max_value=2110))


@given(LOADED, DAYS)
def test_a_scheduled_run_loads_the_current_season_and_only_missing_past_ones(
    loaded, today
):
    current = nfl.current_season(today)

    seasons = nfl.seasons_to_load([], loaded, today)

    assert seasons[0] == current
    assert len(seasons) == len(set(seasons)) <= 1 + nfl.BACKFILL_PER_RUN
    assert all(nfl.FIRST_SEASON <= s < current and s not in loaded for s in seasons[1:])
    skipped = set(range(nfl.FIRST_SEASON, current)) - loaded - set(seasons)
    assert all(s < min(seasons[1:]) for s in skipped)


@given(LOADED, DAYS)
def test_scheduled_runs_fill_every_season_from_1999_within_their_share_of_nights(
    loaded, today
):
    current = nfl.current_season(today)
    missing = set(range(nfl.FIRST_SEASON, current)) - loaded
    nights = max(1, -(-len(missing) // nfl.BACKFILL_PER_RUN))

    for _ in range(nights):
        loaded = loaded | set(nfl.seasons_to_load([], loaded, today))

    assert set(range(nfl.FIRST_SEASON, current + 1)) <= loaded

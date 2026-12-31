"""The season a nflverse load reads."""

from datetime import date

import pytest

from dags.homelab_warehouse import nfl_stats as nfl


@pytest.mark.parametrize(
    ("today", "season"),
    [
        (date(2026, 9, 10), 2025),  # kickoff, a Thursday
        (date(2026, 9, 13), 2025),
        (date(2026, 9, 14), 2026),  # the Monday after
        (date(2026, 12, 17), 2026),
        (date(2027, 2, 14), 2026),  # the playoffs belong to the season they end
        (date(2027, 7, 1), 2026),  # the offseason reloads the season just finished
    ],
)
def test_the_current_season_starts_the_monday_after_kickoff(today, season):
    assert nfl.current_season(today) == season


def test_a_run_loads_the_seasons_asked_for_whatever_the_store_holds():
    today = date(2026, 12, 17)

    assert nfl.seasons_to_load([2000, 1999, 2000], {1999}, today) == [1999, 2000]
    with pytest.raises(ValueError, match=r"\[1998, 2027\] are outside 1999-2026"):
        nfl.seasons_to_load([1998, 2026, 2027], set(), today)

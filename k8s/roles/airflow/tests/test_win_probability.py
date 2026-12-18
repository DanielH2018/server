"""The pre-game win-probability model, its held-out predictions and the check on them."""

import math
import random
from datetime import date

import pytest

from dags.homelab_warehouse import win_probability as wp

DAY = date(2026, 12, 19)


def game(
    season: int, n: int = 0, spread: float | None = 3.0, home=None, away=None, **kw
):
    return wp.Game(
        game_id=f"{season}_{n:04d}",
        season=season,
        week=1 + n % 18,
        game_type="REG",
        gameday=None,
        home_team="PIT",
        away_team="CLE",
        spread_line=spread,
        home_rest=7,
        away_rest=7,
        home_score=home,
        away_score=away,
        **kw,
    )


def simulated_seasons(seasons, coefficients, per_season=600, seed=7):
    rng = random.Random(seed)
    games = []
    for season in seasons:
        for n in range(per_season):
            spread = rng.uniform(-14, 14)
            won = rng.random() < wp.probability(coefficients, (1.0, spread, 0.0))
            games.append(
                game(season, n, spread, home=24 if won else 17, away=17 if won else 24)
            )
    return games


def test_a_row_from_the_store_turns_nflverses_first_play_to_the_home_side():
    row = {
        "game_id": "2026_15_CLE_PIT",
        "season": 2026,
        "week": 15,
        "game_type": "REG",
        "gameday": date(2026, 12, 13),
        "home_team": "PIT",
        "away_team": "CLE",
        "spread_line": 6.5,
        "home_rest": 7,
        "away_rest": 10,
        "home_score": 20,
        "away_score": 23,
        "first_posteam": "CLE",
        "first_wp": 0.3,
        "first_vegas_wp": 0.25,
    }

    parsed = wp.Game.from_row(row)

    assert parsed.nflverse_home_wp == pytest.approx(0.7)
    assert parsed.nflverse_home_vegas_wp == pytest.approx(0.75)
    assert parsed.home_won == 0
    assert parsed.features() == (1.0, 6.5, -3 / 7)
    assert wp.Game.from_row({**row, "first_posteam": "PIT"}).nflverse_home_wp == 0.3


def test_a_tie_and_an_unplayed_game_have_no_outcome():
    assert game(2026, home=20, away=20).home_won is None
    assert game(2026).home_won is None
    assert game(2026, home=21, away=20).home_won == 1


def test_the_fit_recovers_the_coefficients_that_made_the_outcomes():
    truth = (0.1, 0.15, 0.0)
    games = simulated_seasons(range(2010, 2020), truth)

    intercept, spread, _ = wp.fit(games)

    assert intercept == pytest.approx(truth[0], abs=0.08)
    assert spread == pytest.approx(truth[1], abs=0.02)


def test_a_fit_with_no_decided_game_raises():
    with pytest.raises(ValueError, match="no decided game"):
        wp.fit(
            [
                game(2026),
                game(2026, 1, home=10, away=10),
                game(2026, 2, spread=None, home=1, away=0),
            ]
        )


def test_a_season_is_predicted_from_the_seasons_before_it_once_enough_are_loaded():
    games = simulated_seasons(range(2020, 2025), (0.0, 0.15, 0.0), per_season=50)
    games += [game(2025, 1), game(2025, 2, spread=None)]

    predicted = wp.predictions(games)

    by_season = {}
    for p in predicted:
        by_season.setdefault(p.game.season, set()).add(
            (p.trained_from, p.trained_through)
        )
    assert by_season == {
        2023: {(2020, 2022)},
        2024: {(2020, 2023)},
        2025: {(2020, 2024)},
    }
    upcoming = [p for p in predicted if p.game.season == 2025]
    assert [p.game.game_id for p in upcoming] == ["2025_0001"]
    assert upcoming[0].row[wp.COLUMNS.index("home_won")] is None
    assert upcoming[0].home_win_probability > 0.5


def test_every_row_matches_the_tables_columns():
    games = simulated_seasons(range(2020, 2024), (0.0, 0.15, 0.0), per_season=20)

    rows = [p.row for p in wp.predictions(games)]

    assert rows
    assert all(len(row) == len(wp.COLUMNS) for row in rows)
    assert all(f"{column} " in wp.DDL[0] for column in wp.COLUMNS)


def stored(season, n, probability, home_won):
    return {
        "game_id": f"{season}_{n}",
        "season": season,
        "home_win_probability": probability,
        "home_won": home_won,
    }


def test_sound_predictions_are_clean_and_upcoming_games_are_not_needed():
    rows = [stored(2025, n, 0.7, n % 3 != 0) for n in range(300)]

    assert wp.quality_problems(DAY, rows) == []


def test_an_empty_table_is_flagged():
    assert wp.quality_problems(DAY, []) == [
        "nfl_model.predictions holds no prediction on 2026-12-19"
    ]


def test_a_probability_outside_0_to_1_is_flagged():
    problems = wp.quality_problems(DAY, [stored(2025, 1, 1.5, None)])

    assert problems == ["2026-12-19: game 2025_1 home win probability 1.5"]


def test_a_season_worse_than_a_coin_flip_is_flagged_once_enough_games_are_decided():
    wrong = [stored(2024, n, 0.9, 0) for n in range(wp.MIN_JUDGED_GAMES)]
    few = [stored(2026, n, 0.9, 0) for n in range(wp.MIN_JUDGED_GAMES - 1)]

    problems = wp.quality_problems(DAY, wrong + few)

    assert problems == [
        "2026-12-19: season 2024 scores a Brier of 0.810 over 100 games,"
        " worse than a coin flip's 0.25"
    ]


def test_the_brier_score_is_the_mean_squared_error():
    assert wp.brier_score([(0.5, 1), (1.0, 1), (0.0, 1)]) == pytest.approx(1.25 / 3)
    assert math.isclose(wp.probability((0.0, 0.0, 0.0), (1.0, 3.0, 0.0)), 0.5)

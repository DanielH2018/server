"""Properties of `win_probability.predictions` over any set of loaded seasons and outcomes."""

from dataclasses import replace

from hypothesis import given
from hypothesis import strategies as st

from dags.homelab_warehouse import win_probability as wp

SCORES = st.one_of(st.none(), st.tuples(st.integers(0, 50), st.integers(0, 50)))
GAME = st.tuples(
    st.integers(min_value=1999, max_value=2008),
    st.one_of(
        st.none(),
        st.floats(min_value=-20, max_value=20).map(lambda s: round(s * 2) / 2),
    ),
    st.integers(min_value=-7, max_value=7),
    SCORES,
)


def build(drawn) -> list[wp.Game]:
    return [
        wp.Game(
            game_id=f"g{n}",
            season=season,
            week=1,
            game_type="REG",
            gameday=None,
            home_team="PIT",
            away_team="CLE",
            spread_line=spread,
            home_rest=7 + rest,
            away_rest=7,
            home_score=scores[0] if scores else None,
            away_score=scores[1] if scores else None,
        )
        for n, (season, spread, rest, scores) in enumerate(drawn)
    ]


@given(st.lists(GAME, max_size=40))
def test_a_season_is_predicted_only_from_enough_decided_seasons_before_it(drawn):
    games = build(drawn)

    predicted = wp.predictions(games)

    for p in predicted:
        decided_before = {
            g.season
            for g in games
            if g.season < p.game.season
            and g.home_won is not None
            and g.spread_line is not None
        }
        assert p.trained_through < p.game.season
        assert len(decided_before) >= wp.MIN_TRAINING_SEASONS
        assert (p.trained_from, p.trained_through) == (
            min(decided_before),
            max(decided_before),
        )
        assert 0.0 <= p.home_win_probability <= 1.0


@given(st.lists(GAME, max_size=40), st.integers(min_value=1999, max_value=2008), SCORES)
def test_no_outcome_from_a_season_or_later_moves_that_seasons_predictions(
    drawn, season, rescored
):
    games = build(drawn)
    changed = [
        replace(
            g,
            home_score=rescored[0] if rescored else None,
            away_score=rescored[1] if rescored else None,
        )
        if g.season >= season
        else g
        for g in games
    ]

    def of_season(gs):
        return {
            p.game.game_id: p.home_win_probability
            for p in wp.predictions(gs)
            if p.game.season == season
        }

    assert of_season(changed) == of_season(games)

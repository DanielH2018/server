"""A pre-game NFL win-probability model, refit from the sports store and judged on held-out seasons.

The model is a logistic regression on what the schedule knows before kickoff: the home team's
point spread and the two teams' rest. It predicts the home team's chance of winning. Each
season is predicted by a model fit only on the loaded seasons before it, so every stored
prediction is out of sample, the current season's included. A season needs
`MIN_TRAINING_SEASONS` earlier seasons before it is predicted.

nflverse's own win probability is the yardstick. The first play of each game carries its
`wp`, which ignores the spread, and its `vegas_wp`, which uses it. Both are from the
possession team's side, so `Game.from_row` turns them to the home team's side by the play's
`posteam_type`. It does not compare team codes: for a team that has moved, the play file has
the current code and the schedule file the old one.

The `nfl_win_probability` DAG writes `predictions` to `TABLE` each night, and the jupyterlab
image holds this file beside its notebooks, so a notebook fits the same model. Stdlib only,
and it imports nothing from its package, for that reason.

Play-by-play and schedules: nflverse (https://github.com/nflverse/nflverse-data), CC BY 4.0.

Typical usage example:

    games = read_games(conn)
    rows = [p.row for p in predictions(games)]
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

SCHEMA = "nfl_model"
TABLE = f"{SCHEMA}.predictions"
FEATURES = ("intercept", "spread_line", "rest_weeks")
# A model fit on fewer seasons than this is not stored.
MIN_TRAINING_SEASONS = 3
# A weak ridge penalty, so a feature that never varies, such as rest in a toy sample, still fits.
RIDGE = 1e-3
# Newton's method converges in under ten steps on real schedules; this bounds a degenerate sample.
MAX_NEWTON_STEPS = 50
# A coin flip scores 0.25; a season scored on fewer decided games is not judged.
COIN_FLIP_BRIER = 0.25
MIN_JUDGED_GAMES = 100

# The first play nflverse gives a win probability, from the possession team's side.
# Indented, because the Renovate census reads a line opening with FROM in a k8s/ file as a Dockerfile.
GAMES_SQL = """
    SELECT g.game_id, g.season, g.week, g.game_type, g.gameday, g.home_team, g.away_team,
           g.spread_line, g.home_rest, g.away_rest, g.home_score, g.away_score,
           first_play.posteam_type AS first_posteam_type, first_play.wp AS first_wp,
           first_play.vegas_wp AS first_vegas_wp
    FROM nfl.game AS g
    LEFT JOIN (
        SELECT DISTINCT ON (game_id) game_id, posteam_type, wp, vegas_wp
        FROM nfl.play
        WHERE posteam IS NOT NULL AND wp IS NOT NULL
        ORDER BY game_id, play_id
    ) AS first_play USING (game_id)
    WHERE g.season IN (SELECT DISTINCT season FROM nfl.play)
"""

COLUMNS = (
    "game_id",
    "season",
    "week",
    "game_type",
    "gameday",
    "home_team",
    "away_team",
    "spread_line",
    "home_win_probability",
    "home_score",
    "away_score",
    "home_won",
    "nflverse_home_wp",
    "nflverse_home_vegas_wp",
    "trained_from",
    "trained_through",
    "training_games",
)
DDL = (
    f"""CREATE TABLE IF NOT EXISTS {TABLE} (
        game_id text PRIMARY KEY,
        season integer NOT NULL,
        week integer NOT NULL,
        game_type text NOT NULL,
        gameday date,
        home_team text NOT NULL,
        away_team text NOT NULL,
        spread_line double precision NOT NULL,
        home_win_probability double precision NOT NULL,
        home_score integer,
        away_score integer,
        home_won integer,
        nflverse_home_wp double precision,
        nflverse_home_vegas_wp double precision,
        trained_from integer NOT NULL,
        trained_through integer NOT NULL,
        training_games integer NOT NULL
    )""",
)


def _home_side(value: float | None, posteam_type: str | None) -> float | None:
    if value is None:
        return None
    return value if posteam_type == "home" else 1.0 - value


@dataclass(frozen=True)
class Game:
    """One scheduled game, played or not, as the model reads it.

    Attributes:
      spread_line: The home team's expected margin, positive when it is favoured; None
        before the line is set.
      home_rest, away_rest: Days since each team's previous game.
      home_score, away_score: None until the game is played.
      nflverse_home_wp, nflverse_home_vegas_wp: nflverse's `wp` and `vegas_wp` at the
        game's first play, from the home team's side; None before it is played.
    """

    game_id: str
    season: int
    week: int
    game_type: str
    gameday: date | None
    home_team: str
    away_team: str
    spread_line: float | None
    home_rest: int | None
    away_rest: int | None
    home_score: int | None = None
    away_score: int | None = None
    nflverse_home_wp: float | None = None
    nflverse_home_vegas_wp: float | None = None

    @classmethod
    def from_row(cls, row: Mapping) -> "Game":
        """A game from one row `GAMES_SQL` returns."""
        return cls(
            game_id=row["game_id"],
            season=row["season"],
            week=row["week"],
            game_type=row["game_type"],
            gameday=row["gameday"],
            home_team=row["home_team"],
            away_team=row["away_team"],
            spread_line=row["spread_line"],
            home_rest=row["home_rest"],
            away_rest=row["away_rest"],
            home_score=row["home_score"],
            away_score=row["away_score"],
            nflverse_home_wp=_home_side(row["first_wp"], row["first_posteam_type"]),
            nflverse_home_vegas_wp=_home_side(
                row["first_vegas_wp"], row["first_posteam_type"]
            ),
        )

    @property
    def home_won(self) -> int | None:
        """1 when the home team won, 0 when it lost; None for a tie or an unplayed game."""
        if self.home_score is None or self.away_score is None:
            return None
        if self.home_score == self.away_score:
            return None
        return int(self.home_score > self.away_score)

    def features(self) -> tuple[float, ...]:
        """The model's inputs, in `FEATURES` order.

        Raises:
          ValueError: The game has no spread yet.
        """
        if self.spread_line is None:
            raise ValueError(f"game {self.game_id} has no spread")
        rest = ((self.home_rest or 0) - (self.away_rest or 0)) / 7
        return (1.0, float(self.spread_line), rest)


def read_games(conn) -> list[Game]:
    """Every game of every season `nfl.play` holds, from a DB-API connection to the store."""
    cursor = conn.cursor()
    try:
        cursor.execute(GAMES_SQL)
        names = [column[0] for column in cursor.description]
        return [
            Game.from_row(dict(zip(names, row, strict=True)))
            for row in cursor.fetchall()
        ]
    finally:
        cursor.close()


def probability(coefficients: Sequence[float], features: Sequence[float]) -> float:
    """The logistic model's probability for one feature vector."""
    z = math.fsum(c * x for c, x in zip(coefficients, features, strict=True))
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def _penalised_log_likelihood(
    coefficients: Sequence[float], samples: Sequence[tuple[tuple[float, ...], int]]
) -> float:
    total = -RIDGE * math.fsum(c * c for c in coefficients) / 2
    for x, y in samples:
        z = math.fsum(c * v for c, v in zip(coefficients, x, strict=True))
        # log(1 + e^z) without overflow
        softplus = max(z, 0.0) + math.log1p(math.exp(-abs(z)))
        total += y * z - softplus
    return total


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Solve a small positive-definite system by Gaussian elimination with partial pivoting."""
    n = len(vector)
    rows = [matrix[i][:] + [vector[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(col + 1, n):
            factor = rows[r][col] / rows[col][col]
            for k in range(col, n + 1):
                rows[r][k] -= factor * rows[col][k]
    solution = [0.0] * n
    for r in reversed(range(n)):
        tail = math.fsum(rows[r][k] * solution[k] for k in range(r + 1, n))
        solution[r] = (rows[r][n] - tail) / rows[r][r]
    return solution


def fit(games: Iterable[Game]) -> tuple[float, ...]:
    """Fit the coefficients, in `FEATURES` order, on every decided game with a spread.

    Newton's method on the ridge-penalised log-likelihood, halving a step that would lower
    it, until no coefficient moves by more than 1e-9.

    Raises:
      ValueError: No game in `games` is decided and has a spread.
    """
    samples = [
        (game.features(), game.home_won)
        for game in games
        if game.spread_line is not None and game.home_won is not None
    ]
    if not samples:
        raise ValueError("no decided game with a spread to fit on")
    size = len(FEATURES)
    coefficients = [0.0] * size
    current = _penalised_log_likelihood(coefficients, samples)
    for _ in range(MAX_NEWTON_STEPS):
        gradient = [-RIDGE * c for c in coefficients]
        hessian = [[RIDGE if i == j else 0.0 for j in range(size)] for i in range(size)]
        for x, y in samples:
            p = probability(coefficients, x)
            weight = p * (1 - p)
            for i in range(size):
                gradient[i] += (y - p) * x[i]
                for j in range(size):
                    hessian[i][j] += weight * x[i] * x[j]
        step = _solve(hessian, gradient)
        scale = 1.0
        while scale > 1e-12:
            candidate = [c + scale * s for c, s in zip(coefficients, step, strict=True)]
            value = _penalised_log_likelihood(candidate, samples)
            if value >= current:
                break
            scale /= 2
        else:
            break
        coefficients, current = candidate, value
        if max(abs(scale * s) for s in step) < 1e-9:
            break
    return tuple(coefficients)


@dataclass(frozen=True)
class Prediction:
    """One game's home win probability from a model fit on the seasons before the game's."""

    game: Game
    home_win_probability: float
    trained_from: int
    trained_through: int
    training_games: int

    @property
    def row(self) -> tuple:
        """The `TABLE` row, in `COLUMNS` order."""
        game = self.game
        return (
            game.game_id,
            game.season,
            game.week,
            game.game_type,
            game.gameday,
            game.home_team,
            game.away_team,
            game.spread_line,
            self.home_win_probability,
            game.home_score,
            game.away_score,
            game.home_won,
            game.nflverse_home_wp,
            game.nflverse_home_vegas_wp,
            self.trained_from,
            self.trained_through,
            self.training_games,
        )


def predictions(games: Sequence[Game]) -> list[Prediction]:
    """Predict every game with a spread, each season from a model fit on the seasons before it.

    A season is predicted once `MIN_TRAINING_SEASONS` earlier seasons hold a decided game with
    a spread, so the loaded seasons decide which are predicted, gaps included.
    """
    usable = [game for game in games if game.spread_line is not None]
    decided_seasons = sorted({g.season for g in usable if g.home_won is not None})
    out = []
    for season in sorted({game.season for game in usable}):
        earlier = [s for s in decided_seasons if s < season]
        if len(earlier) < MIN_TRAINING_SEASONS:
            continue
        training = [g for g in usable if g.season < season and g.home_won is not None]
        coefficients = fit(training)
        out += [
            Prediction(
                game=game,
                home_win_probability=probability(coefficients, game.features()),
                trained_from=earlier[0],
                trained_through=earlier[-1],
                training_games=len(training),
            )
            for game in usable
            if game.season == season
        ]
    return out


def brier_score(pairs: Sequence[tuple[float, int]]) -> float:
    """The mean squared error of probabilities against 0/1 outcomes; `pairs` must not be empty."""
    return math.fsum((p - y) ** 2 for p, y in pairs) / len(pairs)


def quality_problems(day: date, rows: Sequence[Mapping]) -> list[str]:
    """Every reason the stored predictions are not trustworthy; empty when they are.

    `day` names the check's record. A probability outside 0-1 means a broken fit, and a
    season the model scores worse than a coin flip, over enough decided games, means the
    features or the outcomes were read wrong. Neither needs an upcoming game, so the check
    passes in the offseason.
    """
    if not rows:
        return [f"{TABLE} holds no prediction on {day}"]
    problems = [
        f"{day}: game {row['game_id']} home win probability {row['home_win_probability']}"
        for row in rows
        if not 0.0 <= row["home_win_probability"] <= 1.0
    ]
    by_season: dict[int, list[tuple[float, int]]] = {}
    for row in rows:
        if row["home_won"] is not None:
            by_season.setdefault(row["season"], []).append(
                (row["home_win_probability"], row["home_won"])
            )
    for season, pairs in sorted(by_season.items()):
        if len(pairs) < MIN_JUDGED_GAMES:
            continue
        score = brier_score(pairs)
        if score > COIN_FLIP_BRIER:
            problems.append(
                f"{day}: season {season} scores a Brier of {score:.3f} over {len(pairs)}"
                f" games, worse than a coin flip's {COIN_FLIP_BRIER}"
            )
    return problems

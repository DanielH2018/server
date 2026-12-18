-- One row per player and week. A count nflverse leaves blank is a zero.
select
    season,
    season_type,
    week,
    season || '-' || season_type || '-' || week || '-' || player_id as player_week_key,
    player_id,
    player_name,
    position,
    team,
    opponent_team,
    game_id,
    coalesce(targets, 0) as targets,
    coalesce(receptions, 0) as receptions,
    coalesce(receiving_yards, 0) as receiving_yards,
    coalesce(carries, 0) as carries,
    coalesce(rushing_yards, 0) as rushing_yards,
    fantasy_points_ppr
from {{ source('nfl', 'player_week') }}

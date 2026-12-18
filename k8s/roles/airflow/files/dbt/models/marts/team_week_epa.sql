-- Each team's offence and defence in one week, over pass and run plays with an EPA. The sums
-- stay beside the means, so a season's EPA per play is sum(off_epa) / sum(off_plays).
with plays as (
    select season, season_type, week, offense_team, defense_team, epa
    from {{ ref('stg_nfl__plays') }}
    where (is_pass or is_rush) and epa is not null and offense_team is not null
),

offense as (
    select season, season_type, week, offense_team as team, count(*) as plays, sum(epa) as epa
    from plays
    group by season, season_type, week, offense_team
),

defense as (
    select season, season_type, week, defense_team as team, count(*) as plays, sum(epa) as epa
    from plays
    where defense_team is not null
    group by season, season_type, week, defense_team
)

select
    season,
    week,
    team,
    season || '-' || week || '-' || team as team_week_key,
    coalesce(offense.season_type, defense.season_type) as season_type,
    coalesce(offense.plays, 0) as off_plays,
    coalesce(offense.epa, 0) as off_epa,
    offense.epa / offense.plays as off_epa_per_play,
    coalesce(defense.plays, 0) as def_plays,
    coalesce(defense.epa, 0) as def_epa,
    defense.epa / defense.plays as def_epa_per_play
from offense
full outer join defense using (season, week, team)

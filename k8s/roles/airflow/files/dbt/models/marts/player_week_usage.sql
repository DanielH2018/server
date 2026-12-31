-- Each player's share of the team's targets and carries in one week, for every player with
-- either. The team totals sum the same file, so a week's shares add to one.
-- nflverse leaves a few rows with no team, such as 1999's week 9 for Steve Bono, and a share
-- needs one.
with players as (
    select *
    from {{ ref('stg_nfl__player_weeks') }}
    where team is not null
),

teams as (
    select season, season_type, week, team, sum(targets) as team_targets, sum(carries) as team_carries
    from players
    group by season, season_type, week, team
)

select
    players.season,
    players.season_type,
    players.week,
    players.player_week_key,
    players.team,
    players.player_id,
    players.player_name,
    players.position,
    players.targets,
    teams.team_targets,
    -- nflverse's player file has almost no targets for 2003 to 2008, so a share of them is
    -- blank or 100%.
    case
        when players.season not between 2003 and 2008
            then players.targets::double precision / nullif(teams.team_targets, 0)
    end as target_share,
    players.carries,
    teams.team_carries,
    players.carries::double precision / nullif(teams.team_carries, 0) as carry_share
from players
join teams using (season, season_type, week, team)
where players.targets > 0 or players.carries > 0

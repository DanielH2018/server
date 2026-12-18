-- Each player's batting in one season, summed over every team they played for, with the rate
-- stats. A count Lahman leaves blank is unknown for that era, such as a sacrifice fly before
-- 1954; it counts as zero in plate appearances and on-base percentage.
with seasons as (
    select
        player_id,
        season,
        string_agg(team_id, '/' order by stint) as teams,
        sum(g) as g,
        sum(ab) as ab,
        sum(r) as r,
        sum(h) as h,
        sum(doubles) as doubles,
        sum(triples) as triples,
        sum(hr) as hr,
        sum(rbi) as rbi,
        sum(sb) as sb,
        sum(cs) as cs,
        sum(bb) as bb,
        sum(so) as so,
        coalesce(sum(hbp), 0) as hbp,
        coalesce(sum(sh), 0) as sh,
        coalesce(sum(sf), 0) as sf
    from {{ source('lahman', 'batting') }}
    group by player_id, season
)

select
    seasons.player_id || '-' || seasons.season as player_season_key,
    seasons.player_id,
    people.player_name,
    seasons.season,
    seasons.teams,
    seasons.g,
    seasons.ab + seasons.bb + seasons.hbp + seasons.sh + seasons.sf as pa,
    seasons.ab,
    seasons.r,
    seasons.h,
    seasons.doubles,
    seasons.triples,
    seasons.hr,
    seasons.rbi,
    seasons.sb,
    seasons.cs,
    seasons.bb,
    seasons.so,
    seasons.hbp,
    seasons.sf,
    seasons.h::double precision / nullif(seasons.ab, 0) as avg,
    (seasons.h + seasons.bb + seasons.hbp)::double precision
        / nullif(seasons.ab + seasons.bb + seasons.hbp + seasons.sf, 0) as obp,
    (seasons.h + seasons.doubles + 2 * seasons.triples + 3 * seasons.hr)::double precision
        / nullif(seasons.ab, 0) as slg
from seasons
join {{ ref('stg_lahman__people') }} as people using (player_id)

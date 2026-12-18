-- Each pitcher's season, summed over every team they pitched for, with ERA, WHIP and
-- strikeouts per nine innings computed from outs recorded.
with seasons as (
    select
        player_id,
        season,
        string_agg(team_id, '/' order by stint) as teams,
        sum(w) as w,
        sum(l) as l,
        sum(g) as g,
        sum(gs) as gs,
        sum(sv) as sv,
        sum(ip_outs) as ip_outs,
        sum(h) as h,
        sum(er) as er,
        sum(hr) as hr,
        sum(bb) as bb,
        sum(so) as so
    from {{ source('lahman', 'pitching') }}
    group by player_id, season
)

select
    seasons.player_id || '-' || seasons.season as player_season_key,
    seasons.player_id,
    people.player_name,
    seasons.season,
    seasons.teams,
    seasons.w,
    seasons.l,
    seasons.g,
    seasons.gs,
    seasons.sv,
    seasons.ip_outs / 3.0 as ip,
    seasons.h,
    seasons.er,
    seasons.hr,
    seasons.bb,
    seasons.so,
    27.0 * seasons.er / nullif(seasons.ip_outs, 0) as era,
    3.0 * (seasons.bb + seasons.h) / nullif(seasons.ip_outs, 0) as whip,
    27.0 * seasons.so / nullif(seasons.ip_outs, 0) as so_per_9
from seasons
join {{ ref('stg_lahman__people') }} as people using (player_id)

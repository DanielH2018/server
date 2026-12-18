-- Each passer's week: dropbacks, QB EPA summed and per dropback, and mean CPOE over the throws
-- nflverse gives a completion probability.
select
    season,
    week,
    passer_id,
    season || '-' || week || '-' || passer_id as qb_week_key,
    min(season_type) as season_type,
    min(offense_team) as team,
    min(passer_name) as passer_name,
    count(*) as dropbacks,
    sum(qb_epa) as qb_epa,
    sum(qb_epa) / count(*) as qb_epa_per_dropback,
    count(cpoe) as cpoe_throws,
    avg(cpoe) as cpoe
from {{ ref('stg_nfl__plays') }}
where is_pass and passer_id is not null and qb_epa is not null
group by season, week, passer_id

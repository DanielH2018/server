-- One row per Lahman person with their ID at MLBAM, Retrosheet, Baseball-Reference and
-- FanGraphs, from the Chadwick register. A person reaches the register through their
-- Baseball-Reference ID, or through their Retrosheet ID when that finds no one.
with people as (
    select * from {{ ref('stg_lahman__people') }}
),

register as (
    select * from {{ ref('stg_chadwick__people') }}
)

select
    people.player_id,
    people.player_name,
    people.debut_season,
    coalesce(by_bbref.chadwick_id, by_retro.chadwick_id) as chadwick_id,
    coalesce(by_bbref.mlbam_id, by_retro.mlbam_id) as mlbam_id,
    coalesce(people.retro_id, by_bbref.retro_id, by_retro.retro_id) as retro_id,
    coalesce(people.bbref_id, by_bbref.bbref_id, by_retro.bbref_id) as bbref_id,
    coalesce(by_bbref.fangraphs_id, by_retro.fangraphs_id) as fangraphs_id
from people
left join register as by_bbref on by_bbref.bbref_id = people.bbref_id
left join register as by_retro
    on by_bbref.chadwick_id is null and by_retro.retro_id = people.retro_id

-- One row per Lahman person. Some Negro League players have no first name, so the name is
-- whichever parts exist.
select
    player_id,
    concat_ws(' ', name_first, name_last) as player_name,
    birth_year,
    death_year,
    bats,
    throws,
    debut,
    final_game,
    extract(year from debut)::integer as debut_season,
    bbref_id,
    retro_id
from {{ source('lahman', 'people') }}

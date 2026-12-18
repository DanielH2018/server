-- One row per person in the Chadwick register, with each source's ID named for its source.
select
    key_person as chadwick_id,
    key_mlbam as mlbam_id,
    key_retro as retro_id,
    key_bbref as bbref_id,
    key_fangraphs as fangraphs_id,
    concat_ws(' ', name_first, name_last) as person_name,
    mlb_played_first,
    mlb_played_last
from {{ source('chadwick', 'people') }}

-- One row per play. The 0/1 flags become booleans, and a scramble's quarterback is its passer,
-- as nflfastR counts dropbacks, because nflverse names a scrambler only as the rusher.
select
    game_id,
    play_id,
    game_id || '-' || play_id as play_key,
    season,
    season_type,
    week,
    game_date,
    posteam as offense_team,
    defteam as defense_team,
    play_type,
    coalesce(pass, 0) = 1 as is_pass,
    coalesce(rush, 0) = 1 as is_rush,
    coalesce(qb_scramble, 0) = 1 as is_scramble,
    coalesce(sack, 0) = 1 as is_sack,
    coalesce(
        passer_player_id,
        case when qb_scramble = 1 then rusher_player_id end
    ) as passer_id,
    coalesce(
        passer_player_name,
        case when qb_scramble = 1 then rusher_player_name end
    ) as passer_name,
    receiver_player_id as receiver_id,
    rusher_player_id as rusher_id,
    down,
    ydstogo,
    yardline_100,
    yards_gained,
    air_yards,
    ep,
    epa,
    qb_epa,
    wp,
    wpa,
    cp,
    cpoe
from {{ source('nfl', 'play') }}

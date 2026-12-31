-- A share outside 0 to 1 means a team total that misses some of its players' rows.
select *
from {{ ref('player_week_usage') }}
where target_share not between 0 and 1
   or carry_share not between 0 and 1

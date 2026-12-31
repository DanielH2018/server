-- The source holds almost no targets for these seasons, so any share of them misleads.
select *
from {{ ref('player_week_usage') }}
where season between 2003 and 2008
  and target_share is not null

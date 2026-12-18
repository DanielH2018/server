-- A rate outside 0 to 1 means a summed count that double-counts a stint or drops one.
select *
from {{ ref('batting_season') }}
where avg not between 0 and 1
   or obp not between 0 and 1

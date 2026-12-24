-- model build_granite_payout_2
with source as (
  select * from base_granite_payout
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  -- step 8
  cast(id as string) as id,
  -- step 10
  -- step 11
  cast(id as string) as id,
  evt_time,
  status,
  updated_at
from source where status != 'void'

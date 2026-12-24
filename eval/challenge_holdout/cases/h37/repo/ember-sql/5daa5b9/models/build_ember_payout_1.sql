-- model build_ember_payout_1
with source as (
  select * from src_ember_payout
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
  -- step 13
  evt_time,
  status,
  updated_at
from source where status != 'void'

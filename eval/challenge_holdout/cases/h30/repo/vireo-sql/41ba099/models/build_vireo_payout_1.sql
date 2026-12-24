-- model build_vireo_payout_1
with source as (
  select * from src_vireo_payout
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
  price_pence,
  status,
  updated_at
from source where status != 'void'

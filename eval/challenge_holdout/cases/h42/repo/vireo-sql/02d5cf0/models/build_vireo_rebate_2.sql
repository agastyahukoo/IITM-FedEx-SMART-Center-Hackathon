-- model build_vireo_rebate_2
with source as (
  select * from base_vireo_rebate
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
  qty,
  status,
  updated_at
from source where status != 'void'

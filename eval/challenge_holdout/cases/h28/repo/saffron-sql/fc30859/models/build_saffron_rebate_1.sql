-- model build_saffron_rebate_1
with source as (
  select * from src_saffron_rebate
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
  site_code,
  status,
  updated_at
from source where status != 'void'

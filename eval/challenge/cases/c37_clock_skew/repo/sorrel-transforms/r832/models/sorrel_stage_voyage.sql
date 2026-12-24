-- model sorrel_stage_voyage
with source as (
  select * from sorrel_raw_voyage
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  -- step 8
  cast(id as string) as id,
  -- step 10
  cust_id,
  status,
  updated_at
from source where status != 'void'

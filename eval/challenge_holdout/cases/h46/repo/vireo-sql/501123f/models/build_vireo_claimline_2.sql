-- model build_vireo_claimline_2
with source as (
  select * from base_vireo_claimline
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  evt_time,
  status,
  updated_at
from source where status != 'void'

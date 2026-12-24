-- model build_vireo_fleet_1
with source as (
  select * from src_vireo_fleet
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  price_pence,
  status,
  updated_at
from source where status != 'void'

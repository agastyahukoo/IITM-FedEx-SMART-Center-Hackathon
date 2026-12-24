-- model build_saffron_fleet_4
with source as (
  select * from clean_saffron_fleet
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

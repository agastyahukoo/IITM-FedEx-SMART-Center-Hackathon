-- model build_drift_fleet_2
with source as (
  select * from base_drift_fleet
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  -- step 8
  qty,
  status,
  updated_at
from source where status != 'void'

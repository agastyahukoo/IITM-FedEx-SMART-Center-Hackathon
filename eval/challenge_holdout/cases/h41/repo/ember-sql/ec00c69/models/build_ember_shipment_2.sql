-- model build_ember_shipment_2
with source as (
  select * from base_ember_shipment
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

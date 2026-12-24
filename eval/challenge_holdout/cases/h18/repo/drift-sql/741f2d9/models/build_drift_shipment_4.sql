-- model build_drift_shipment_4
with source as (
  select * from clean_drift_shipment
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  -- step 8
  evt_time,
  status,
  updated_at
from source where status != 'void'

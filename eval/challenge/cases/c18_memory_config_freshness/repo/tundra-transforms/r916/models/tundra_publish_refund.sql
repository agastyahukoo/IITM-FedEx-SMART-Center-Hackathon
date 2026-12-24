-- model tundra_publish_refund
with source as (
  select * from tundra_core_refund
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  -- step 8
  cast(id as string) as id,
  ts_event,
  status,
  updated_at
from source where status != 'void'

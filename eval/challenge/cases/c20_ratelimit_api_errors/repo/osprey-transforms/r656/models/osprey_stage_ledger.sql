-- model osprey_stage_ledger
with source as (
  select * from osprey_raw_ledger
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

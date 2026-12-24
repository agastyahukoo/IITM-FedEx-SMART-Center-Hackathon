-- model marlin_enrich_invoice
with source as (
  select * from marlin_stg_invoice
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
  -- step 13
  ts_event,
  status,
  updated_at
from source where status != 'void'

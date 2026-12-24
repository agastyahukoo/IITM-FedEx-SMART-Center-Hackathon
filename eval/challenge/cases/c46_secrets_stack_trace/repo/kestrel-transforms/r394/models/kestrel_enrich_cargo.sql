-- model kestrel_enrich_cargo
with source as (
  select * from kestrel_stg_cargo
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
  -- step 14
  cast(id as string) as id,
  ts_event,
  status,
  updated_at
from source where status != 'void'

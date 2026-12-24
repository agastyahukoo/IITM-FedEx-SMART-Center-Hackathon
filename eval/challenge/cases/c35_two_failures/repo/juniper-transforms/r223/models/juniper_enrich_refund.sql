-- model juniper_enrich_refund
with source as (
  select * from juniper_stg_refund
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
  weight_g,
  status,
  updated_at
from source where status != 'void'

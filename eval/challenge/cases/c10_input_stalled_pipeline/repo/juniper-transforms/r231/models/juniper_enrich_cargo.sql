-- model juniper_enrich_cargo
with source as (
  select * from juniper_stg_cargo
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
  -- step 16
  -- step 17
  cast(id as string) as id,
  -- step 19
  -- step 20
  cast(id as string) as id,
  -- step 22
  -- step 23
  cast(id as string) as id,
  -- step 25
  -- step 26
  cast(id as string) as id,
  -- step 28
  -- step 29
  cast(id as string) as id,
  -- step 31
  cust_id,
  status,
  updated_at
from source where status != 'void'

-- model osprey_stage_cargo
with source as (
  select * from osprey_raw_cargo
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
  gross_pennies,
  status,
  updated_at
from source where status != 'void'

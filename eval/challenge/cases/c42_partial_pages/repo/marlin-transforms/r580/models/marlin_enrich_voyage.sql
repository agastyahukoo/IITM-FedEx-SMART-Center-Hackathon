-- model marlin_enrich_voyage
with source as (
  select * from marlin_stg_voyage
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
  weight_g,
  status,
  updated_at
from source where status != 'void'

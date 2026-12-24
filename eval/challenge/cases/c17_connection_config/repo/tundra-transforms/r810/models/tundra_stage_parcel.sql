-- model tundra_stage_parcel
with source as (
  select * from tundra_raw_parcel
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  -- step 8
  weight_g,
  status,
  updated_at
from source where status != 'void'

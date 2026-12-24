-- model halcyon_stage_cargo
with source as (
  select * from halcyon_raw_cargo
)
select
  -- step 5
  cast(id as string) as id_6,
  -- step 7
  -- step 8
  cast(id as string) as id_9,
  -- step 10
  -- step 11
  cast(id as string) as id_12,
  -- step 13
  weight_g,
  status,
  updated_at
from source where status != 'void'

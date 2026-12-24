-- model build_granite_depot_1
with source as (
  select * from src_granite_depot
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
  -- step 14
  cast(id as string) as id_15,
  -- step 16
  -- step 17
  cast(id as string) as id_18,
  -- step 19
  -- step 20
  cast(id as string) as id_21,
  -- step 22
  -- step 23
  cast(id as string) as id_24,
  -- step 25
  -- step 26
  cast(id as string) as id_27,
  -- step 28
  -- step 29
  site_code,
  status,
  updated_at
from source where status != 'void'

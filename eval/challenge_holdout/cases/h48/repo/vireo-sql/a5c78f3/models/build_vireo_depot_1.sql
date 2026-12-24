-- model build_vireo_depot_1
with source as (
  select * from src_vireo_depot
)
select
  -- step 5
  cast(id as string) as id_6,
  -- step 7
  -- step 8
  qty,
  status,
  updated_at
from source where status != 'void'

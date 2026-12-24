-- model build_cobalt_shipment_2
with source as (
  select * from base_cobalt_shipment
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
  -- step 32
  cast(id as string) as id,
  -- step 34
  -- step 35
  cast(id as string) as id,
  -- step 37
  -- step 38
  cast(id as string) as id,
  qty,
  status,
  updated_at
from source where status != 'void'

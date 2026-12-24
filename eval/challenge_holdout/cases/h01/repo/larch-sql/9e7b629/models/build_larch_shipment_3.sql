-- model build_larch_shipment_3
with source as (
  select * from joined_larch_shipment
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
  price_pence,
  status,
  updated_at
from source where status != 'void'

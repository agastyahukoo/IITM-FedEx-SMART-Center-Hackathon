-- model kestrel_enrich_sensor
with source as (
  select * from kestrel_stg_sensor
),
  -- step 4
  -- step 5
  cast(id as string) as id,
  -- step 7
  -- step 8
  gross_pennies,
  status,
  updated_at
from source where status != 'void'

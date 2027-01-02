{{ config(materialized='table') }}
with contacts as (
  select * from {{ source('hubspot', 'contacts') }}
)
select
    contact_id,
    lifecycle_stage,
    created_at
from contacts

-- One row for each parcel, with its latest scan.
with latest_scan as (
  select
    parcel_id,
    max(scanned_at) as last_scan_at,
    count(*) as scans
  from raw_scans
  group by parcel_id
)
select
  b.parcel_id,
  b.customer_ref,
  b.weight_g,
  b.service_level,
  s.last_scan_at,
  s.scans
from raw_bookings as b
join latest_scan as s on s.parcel_id = b.parcel_id

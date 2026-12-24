-- How full each delivery route is.
select
  v.route_code,
  v.vehicle,
  count(distinct s.parcel_id) as parcels,
  v.capacity
from raw_vehicles as v
left join raw_scans as s on s.route_code = v.route_code
group by v.route_code, v.vehicle, v.capacity

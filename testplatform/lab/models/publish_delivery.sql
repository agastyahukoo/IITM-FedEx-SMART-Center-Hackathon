-- The figures that the delivery dashboard shows.
select
  p.service_level,
  count(*) as parcels,
  sum(p.weight_g) as weight_g,
  (
    select r.route_code
    from route_load as r
    where r.batch = :batch
    order by r.parcels desc, r.route_code
    limit 1
  ) as busiest_route
from parcel_status as p
where p.batch = :batch
group by p.service_level

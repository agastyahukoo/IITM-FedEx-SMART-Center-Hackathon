insert into mart.orders_daily
select order_date, count(*) as n
from raw.orders
where status = 'shipped'
group by order_date

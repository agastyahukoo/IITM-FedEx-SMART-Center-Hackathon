with source as (
  select * from basalt_sensor_feed
  where batch_id = @batch_id
),
cleaned as (
  select
    order_id,
    customer_ref,
    region,
    currency,
    placed_at,
    status,
    channel,
    discount_code,
    tax_minor,
    src.temp_mc as temp_mc,
    shipping_minor
  from source as src
  where status != 'void'
)
select * from cleaned

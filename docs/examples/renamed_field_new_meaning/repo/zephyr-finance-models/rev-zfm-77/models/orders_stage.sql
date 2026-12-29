with source as (
  select * from zephyr_raw_orders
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
    src.net_cents as net_cents,
    shipping_minor
  from source as src
  where status != 'void'
)
select * from cleaned

with source as (
  select * from quillon_sales_intake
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
    src.amt_cents as amt_cents,
    shipping_minor
  from source as src
  where status != 'void'
)
select * from cleaned

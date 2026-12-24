-- daily orders mart
CREATE OR REPLACE TABLE mart.orders_daily AS
SELECT
  order_id,
  order_ts,
  amount,
  customer_ref,
  region
FROM raw.orders
WHERE DATE(order_ts) = @run_date

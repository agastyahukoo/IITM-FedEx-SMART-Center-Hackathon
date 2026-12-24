-- price each order
SELECT
  order_id,
  unit_price * quantity AS gross
FROM tulip_raw_orders

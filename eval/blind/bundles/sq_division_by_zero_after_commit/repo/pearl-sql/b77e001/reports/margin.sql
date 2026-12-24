SELECT
  sku,
  (revenue - cost) / units AS unit_margin
FROM pearl_sales

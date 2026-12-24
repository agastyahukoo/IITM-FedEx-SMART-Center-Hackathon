SELECT
  sku,
  SAFE_DIVIDE(revenue - cost, units) AS unit_margin
FROM pearl_sales

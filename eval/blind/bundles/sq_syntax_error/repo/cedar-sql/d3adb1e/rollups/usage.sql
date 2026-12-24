SELECT
  meter_id,
  SUM(kwh) AS kwh
FROM cedar_raw_usage
GROUP BY meter_id
WHERE kwh >= 0

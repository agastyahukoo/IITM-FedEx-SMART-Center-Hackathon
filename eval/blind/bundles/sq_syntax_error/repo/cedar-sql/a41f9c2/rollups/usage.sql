SELECT
  meter_id,
  SUM(kwh) AS kwh
FROM cedar_raw_usage
WHERE kwh >= 0
GROUP BY meter_id

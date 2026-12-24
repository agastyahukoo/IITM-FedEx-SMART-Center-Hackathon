SELECT
  region,
  SUM(amount) AS total
FROM raw.refunds;
GROUP BY region

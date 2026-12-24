-- shape berth calls for the mart
SELECT
  c.call_id,
  c.vessel_ref,
  c.arrived_at,
  c.departed_at,
  r.berth_name,
  TIMESTAMP_DIFF(c.departed_at, c.arrived_at, MINUTE) AS dwell_minutes,
  c.berth_cdoe
FROM ferro_calls AS c
JOIN ferro_ref_berths AS r ON r.berth_code = c.berth_code

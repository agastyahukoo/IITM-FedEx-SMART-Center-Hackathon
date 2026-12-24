SELECT
  trade_id,
  PARSE_DATE('%Y-%m-%d', settles_on) AS settles_on
FROM ivory_raw_trades

SELECT
  c.claim_id,
  p.holder
FROM quartz_raw_claims c
JOIN quartz_raw_policies p ON p.policy_no = c.policy_ref

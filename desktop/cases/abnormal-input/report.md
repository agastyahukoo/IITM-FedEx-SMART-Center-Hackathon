# Incident INC-01MB0H4K998AARHKZM96FPKR62 (revision 1)

## Decision
This revision asks for a decision on the proposed data reconciliation for zephyr_stage_orders.
- Failing component: zephyr_stage_orders
- Consequence: zephyr-sales-dashboard is affected: delivery is past its deadline. zephyr-finance-extract is at risk. (D1, E2, E3, E5)
- Cause confidence: **Medium** · Advice confidence: **Medium**
- Strongest objection: Could another cause fit (H24)? The same batch was loaded by more than one successful run, so its rows are repeated. It stays unresolved: the records that would settle it are not among those available to read.
- First safety blocker: Keep the affected batch apart, so that nothing reads it before the checks are done
- Open first: E23, batch manifest; the proposal rests on it
- Awaiting review. No change was applied.

## What broke
**zephyr_stage_orders** failed first, at 2026-12-14T09:02:05Z. Verdict: **REAL** — verified policy violation: 15 min past the deadline for the 2026-12-14T09:00:00Z batch (D1)
Severity: **S2** — a critical consumer misses its deadline
- Criticality: zephyr-finance-extract counts as critical [raises it] (E40, E41)
- Affected dependencies: 3 components depend on zephyr_stage_orders. Of the reports and extracts among them, 1 confirmed affected and 1 at risk [raises it] (E8, E14, E15)
- Business impact: dashboard zephyr-sales-dashboard is affected, extract zephyr-finance-extract is at risk [raises it] (D1, E2, E3, E5, E6, E7)
- Data availability: the output of zephyr_stage_orders for batch 2026-12-14T09:00:00Z is missing [noted] (E20)
- Agreed deadline: the delivery deadline was missed by 15 minutes [raises it] (D1)
- Duration and extent: one batch so far, first seen at 2026-12-14T09:02:05Z, 33 minutes before the last record that was read [noted] (E20)

## Why
The input was already abnormal: the number of partitions of zephyr_raw_orders was 48, against a usual 24.

## What should change
The batch of zephyr_raw_orders has to be reconciled with its source, because its profile departs from the usual: the number of partitions of zephyr_raw_orders was 48, against a usual 24 (D2). Isolate the batch until the owner of zephyr-orders-producer confirms the values or sends them again; do not fill the gap downstream. (D1, D2, E2, E5, E6, E7)

Status: proposed_not_applied · No change applied

## How sure
Cause grade: **Medium**; failure class: data_quality. rival H24 is unresolved
Still open: Could another cause fit (H24)? The same batch was loaded by more than one successful run, so its rows are repeated. It stays unresolved: the records that would settle it are not among those available to read.

## Evidence chain
zephyr-sales-dashboard — delivery is 15 minutes past deadline (C1)
zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (C2)
The input was already abnormal: the number of partitions of zephyr_raw_orders was 48, against a usual 24. This explains the failure of zephyr_stage_orders. (C3)
The cause is graded Medium. (C3)

1. [established] zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
2. [established] zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E20)
3. [established] The input was already abnormal: the number of partitions of zephyr_raw_orders was 48, against a usual 24. This explains the failure of zephyr_stage_orders. (E23, E24, E25, E26, E27, E28, E29, E30, E31, E32)

## How the failure travelled
1. **zephyr_stage_orders** failed, the first component to fail (E20)
2. **zephyr_publish_orders** was skipped (E13, E14)
3. **zephyr-sales-dashboard** has not received the batch that was due, where the alert was raised (D1, E8)

## Upstream of zephyr_stage_orders
- zephyr_raw_orders (table) received all 48 parts of this batch
- zephyr-orders-producer (service) has no recorded state for this batch

## Downstream of zephyr_stage_orders
- zephyr_publish_orders (task) was skipped
- zephyr-finance-extract (extract) is at risk: next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure
- zephyr-sales-dashboard (dashboard) has not received the batch that was due

## Impact
- zephyr-finance-extract: at_risk — next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure
- zephyr-sales-dashboard: confirmed_affected — delivery is past its deadline

## Recommendation
Review decision: awaiting_review
Target: zephyr_stage_orders

## Conditions for this advice
2 of 3 hold. Policy: data_quality 1.1.
- Settle before applying: Is the affected batch kept apart? only a person can settle this before the change is carried out. Needed: Keep the affected batch apart, so that nothing reads it before the checks are done

## Affected components
- zephyr_stage_orders: failed first; the advice is about this component
- zephyr-finance-extract: at risk while the batch is missing
- zephyr-sales-dashboard: already affected by the failure
- zephyr_publish_orders: reads what zephyr_stage_orders writes

## Look at before acting
- Does the output of zephyr_stage_orders already hold rows of the affected batch? Expected: No record that was read states it; the owner of zephyr_stage_orders has to. Otherwise: Do not rerun. Have the owner remove or complete the partial output first.

## Look at after acting
- How does zephyr_stage_orders end for the affected batch? Expected: it succeeds, with one published output for the batch Otherwise: Release the isolated batch unchanged if the owner confirms the values are right.

## Prerequisites
- The affected batch is kept apart, so that nothing reads it before the checks are done
- Before retrying, team-data-platform verifies the affected batch key, checks for partial writes, and confirms that repeating the operation cannot duplicate published output
- Keep the affected batch apart, so that nothing reads it before the checks are done

## Risks
- The change has not been tested against production data.
- Consumers that already read the batch keep the abnormal values until they are refreshed.

## Validation
- Proposed check: compare totals and null rates of zephyr_raw_orders with the previous healthy batches

## Stop conditions
- Stop if the owner of the data confirms that the values are right.
- Stop if zephyr_stage_orders fails again in a separate run of the affected batch, with this error or another one.
- Stop before the batch is released if a key is missing or repeated, or if totals, row counts or a null rate do not match the source batch and no record explains the difference.

## Rollback
Release the isolated batch unchanged if the owner confirms the values are right.

## Catch it next time
This check would have caught it at 09:00 UTC, 2 minutes before the failure, and stays quiet on 7 earlier readings.
- Check: The number of partitions of zephyr_raw_orders stays close to its recent values, which were all 24.
- When: each time zephyr_raw_orders is loaded, before anything reads it
- 2026-12-14 06:00:00 UTC, quiet: number of partitions 24 (E27)
- 2026-12-14 06:30:00 UTC, quiet: number of partitions 24 (E28)
- 2026-12-14 07:00:00 UTC, quiet: number of partitions 24 (E29)
- 2026-12-14 07:30:00 UTC, quiet: number of partitions 24 (E30)
- 2026-12-14 08:00:00 UTC, quiet: number of partitions 24 (E31)
- 2026-12-14 09:00:00 UTC, fires: number of partitions 48 (E32)
- It was replayed over the records of this incident only. Tracer has not set it up anywhere.

## Challenge this fix (hypothetical, not a result)
Not available: the advice proposes no exact change, so there is nothing to compare

## AI contribution
The model did not take part in this run; every result comes from rules over the evidence.
Reasoning: rules only.
- planner: disabled — checks ordered by rules: identity resolution, separation of hypotheses, cost, name Effect: none; checks ordered by rules: identity resolution, separation of hypotheses, cost, name.
- diagnostician: disabled — claims and grade from rules only Effect: none; claims and grade from rules only.
- adviser: disabled — recommendation worded by rules Effect: none; recommendation worded by rules.
- narrator: disabled — summary built from the validated claims by rules Effect: none; summary built from the validated claims by rules.

## Confirmed by the records
- zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
- zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E20)
- The input was already abnormal: the number of partitions of zephyr_raw_orders was 48, against a usual 24. This explains the failure of zephyr_stage_orders. (E23, E24, E25, E26, E27, E28)
- zephyr-finance-extract at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E40, E41)
- zephyr-sales-dashboard affected delivery is past its deadline (D1, E2, E3, E5, E6, E7)

## Evidence that was available
2 alert, 9 task run, 1 repo file, 2 service log, 5 lineage edge, 5 asset catalog, 10 batch manifest, 1 delivery policy, 2 schema snapshot, 2 deployment event, 2 freshness sample, 2 consumer schedule, 1 maintenance window

## Records of this run
- Package: /api/v1/incidents/INC-01MB0H4K998AARHKZM96FPKR62/packages/1
- Trace: /api/v1/runs/run_01MB0H4K998AARHKZM96FPKR63/trace
- Usage: /api/v1/runs/run_01MB0H4K998AARHKZM96FPKR63/usage

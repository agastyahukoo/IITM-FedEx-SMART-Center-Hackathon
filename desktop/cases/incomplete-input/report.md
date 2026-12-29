# Incident INC-01MB0H4HVG8M208MF1WBA9ZVFJ (revision 1)

## Decision
This revision asks for a decision on the proposed wait and recheck for zephyr_stage_orders.
- Failing component: zephyr_stage_orders
- Consequence: zephyr-sales-dashboard is affected: delivery is past its deadline. zephyr-finance-extract is at risk. (D1, E2, E3, E5)
- Cause confidence: **High** · Advice confidence: **Medium**
- Strongest objection: Is the output free of rows from the failed attempt? No record shows what the failed attempt left behind.
- First safety blocker: Confirm that the output of zephyr_stage_orders holds no rows that the failed attempt left for the affected batch
- Open first: E24, batch manifest; the proposal rests on it
- Awaiting review. No change was applied.

## What broke
**zephyr_stage_orders** failed first, at 2026-12-14T09:02:05Z. Verdict: **REAL** — verified policy violation: 15 min past the deadline for the 2026-12-14T09:00:00Z batch (D1)
Severity: **S2** — a critical consumer misses its deadline
- Criticality: zephyr-finance-extract counts as critical [raises it] (E32, E33)
- Affected dependencies: 3 components depend on zephyr_stage_orders. Of the reports and extracts among them, 1 confirmed affected and 1 at risk [raises it] (E8, E14, E15)
- Business impact: dashboard zephyr-sales-dashboard is affected, extract zephyr-finance-extract is at risk [raises it] (D1, E2, E3, E5, E6, E7)
- Data availability: the output of zephyr_stage_orders for batch 2026-12-14T09:00:00Z is missing [noted] (E20)
- Agreed deadline: the delivery deadline was missed by 15 minutes [raises it] (D1)
- Duration and extent: one batch so far, first seen at 2026-12-14T09:02:05Z, 33 minutes before the last record that was read [noted] (E20)

## Why
The input batch of zephyr_raw_orders was incomplete: 9 of 12 partitions arrived and its count check is failed.

## What should change
Wait for the batch 2026-12-14T09:00:00Z of zephyr_raw_orders to be complete: 9 of 12 partitions arrived. Ask the owner of zephyr-orders-producer (team-orders) to deliver what is missing, then rerun zephyr_stage_orders (run sched-0900). Do not run it on the partial input, and do not relax its completeness check. (D1, E2, E5, E6, E7, E20)

Status: proposed_not_applied · No change applied

## How sure
Cause grade: **High**; failure class: data_pipeline. mechanism claim established · every link from the immediate cause to the symptom established; what set it off is not on record

## Evidence chain
zephyr-sales-dashboard — delivery is 15 minutes past deadline (C1)
zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (C2)
The input batch of zephyr_raw_orders was incomplete: 9 of 12 partitions arrived and its count check is failed. This explains the failure of zephyr_stage_orders. (C3)
The cause is graded High. (C3)

1. [established] zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
2. [established] zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E20)
3. [established] The input batch of zephyr_raw_orders was incomplete: 9 of 12 partitions arrived and its count check is failed. This explains the failure of zephyr_stage_orders. (E24)

## How the failure travelled
1. **zephyr_stage_orders** failed, the first component to fail (E20)
2. **zephyr_publish_orders** was skipped (E13, E14)
3. **zephyr-sales-dashboard** has not received the batch that was due, where the alert was raised (D1, E8)

## Upstream of zephyr_stage_orders
- zephyr_raw_orders (table) received 9 of 12 parts of this batch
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
1 of 3 hold. Policy: data_pipeline 1.2.
- Settle before applying: Is the output free of rows from the failed attempt? no record shows what the failed attempt left behind. Needed: Confirm that the output of zephyr_stage_orders holds no rows that the failed attempt left for the affected batch
- Settle before applying: Does a rerun replace the batch instead of adding to it? only a person can settle this before the change is carried out. Needed: Confirm that a rerun of zephyr_stage_orders replaces the affected batch and does not add to it

## Affected components
- zephyr_stage_orders: failed first; the advice is about this component
- zephyr-finance-extract: at risk while the batch is missing
- zephyr-sales-dashboard: already affected by the failure
- zephyr_publish_orders: reads what zephyr_stage_orders writes

## Look at before acting
- Does the output of zephyr_stage_orders already hold rows of the affected batch? Expected: No record that was read states it; the owner of zephyr_stage_orders has to. Otherwise: Do not rerun. Have the owner remove or complete the partial output first.
- How many partitions of zephyr_raw_orders have arrived? Expected: 12 of 12; 9 had arrived when the manifest was sealed (E24) Otherwise: Keep waiting or escalate to the sender. Do not run on a partial input.

## Look at after acting
- How does zephyr_stage_orders end for the affected batch? Expected: it succeeds, with one published output for the batch Otherwise: Nothing needs to be undone, because no code or setting changes. Keep the last verified output marked stale until the rerun has passed its checks.

## Prerequisites
- Find out from zephyr-orders-producer why the delivery stopped
- Before retrying, team-data-platform verifies the affected batch key, checks for partial writes, and confirms that repeating the operation cannot duplicate published output
- Confirm that the output of zephyr_stage_orders holds no rows that the failed attempt left for the affected batch
- Confirm that a rerun of zephyr_stage_orders replaces the affected batch and does not add to it

## Risks
- The change has not been tested against production data.
- Every consumer of zephyr_stage_orders stays without the batch until the input is complete.

## Validation
- Proposed check: confirm all partitions of zephyr_raw_orders have arrived and its count check passes before the rerun

## Stop conditions
- Stop waiting and ask the owner if the input of zephyr_stage_orders is still incomplete when the next batch is due.
- Stop before the rerun if the output of zephyr_stage_orders already holds rows of the affected batch.

## Rollback
Nothing needs to be undone, because no code or setting changes. Keep the last verified output marked stale until the rerun has passed its checks.

## Catch it next time
This check would have caught it at 09:01 UTC, 1 minute before the failure, and stays quiet on 1 earlier reading.
- Check: The batch of zephyr_raw_orders has every partition and passes its count check.
- When: before zephyr_stage_orders starts on a batch
- 2026-12-14 08:31:00 UTC, quiet: 12 of 12 partitions (E23)
- 2026-12-14 09:01:00 UTC, fires: 9 of 12 partitions, its count check failed (E24)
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
- The input batch of zephyr_raw_orders was incomplete: 9 of 12 partitions arrived and its count check is failed. This explains the failure of zephyr_stage_orders. (E24)
- zephyr-finance-extract at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E32, E33)
- zephyr-sales-dashboard affected delivery is past its deadline (D1, E2, E3, E5, E6, E7)

## Evidence that was available
2 alert, 9 task run, 1 repo file, 2 service log, 5 lineage edge, 5 asset catalog, 2 batch manifest, 1 delivery policy, 2 schema snapshot, 2 deployment event, 2 freshness sample, 2 consumer schedule, 1 maintenance window

## Missing evidence
- silent-failure baseline for zephyr_raw_orders: only 1 comparable points, need 7

## Records of this run
- Package: /api/v1/incidents/INC-01MB0H4HVG8M208MF1WBA9ZVFJ/packages/1
- Trace: /api/v1/runs/run_01MB0H4HVG8M208MF1WBA9ZVFK/trace
- Usage: /api/v1/runs/run_01MB0H4HVG8M208MF1WBA9ZVFK/usage

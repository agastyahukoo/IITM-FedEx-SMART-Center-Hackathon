# Incident INC-01MB0H49VM4QAE8Z2XRTBWQ3SD (revision 1)

## Decision
This revision asks for a decision on the proposed code change for zephyr_stage_orders, in models/orders_stage.sql.
- Failing component: zephyr_stage_orders
- Consequence: zephyr-sales-dashboard is affected: delivery is past its deadline. zephyr-finance-extract is at risk. (D1, E2, E3, E5)
- Cause confidence: **High** · Advice confidence: **High**
- Strongest objection: The proposal rests on one source: data contract version 2.14 of zephyr_raw_orders. (E27)
- First safety blocker: Confirm that models/orders_stage.sql still has the state shown here
- Open first: E27, data contract; the proposal rests on it
- Awaiting review. No change was applied.

## What broke
**zephyr_stage_orders** failed first, at 2026-12-14T09:02:05Z. Verdict: **REAL** — verified policy violation: 15 min past the deadline for the 2026-12-14T09:00:00Z batch (D1)
Severity: **S2** — a critical consumer misses its deadline
- Criticality: zephyr-finance-extract counts as critical [raises it] (E35, E36)
- Affected dependencies: 3 components depend on zephyr_stage_orders. Of the reports and extracts among them, 1 confirmed affected and 1 at risk [raises it] (E8, E14, E15)
- Business impact: dashboard zephyr-sales-dashboard is affected, extract zephyr-finance-extract is at risk [raises it] (D1, E2, E3, E5, E6, E7)
- Data availability: the output of zephyr_stage_orders for batch 2026-12-14T09:00:00Z is missing [noted] (E20)
- Agreed deadline: the delivery deadline was missed by 15 minutes [raises it] (D1)
- Duration and extent: one batch so far, first seen at 2026-12-14T09:02:05Z, 33 minutes before the last record that was read [noted] (E20)

## Why
net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started.

## What should change
Read the new field net_amount_minor where the query reads net_cents; the output name net_cents stays. (D1, E2, E5, E6, E7, E19)

**PROPOSED, NOT APPLIED** · zephyr-finance-models · models/orders_stage.sql · line 16

```diff
--- a/models/orders_stage.sql
+++ b/models/orders_stage.sql
@@ -13,7 +13,7 @@
     channel,
     discount_code,
     tax_minor,
-    src.net_cents as net_cents,
+    src.net_amount_minor as net_cents,
     shipping_minor
   from source as src
   where status != 'void'
```

Status: proposed_not_applied · No change applied

## How sure
Cause grade: **High**; failure class: schema_contract. mechanism claim established · every link from trigger to symptom established

## Evidence chain
zephyr-sales-dashboard — delivery is 15 minutes past deadline (C1)
zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (C2)
net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (C3)
Both runs used the same reader code revision. (C4)
Line 16 of models/orders_stage.sql still reads net_cents. (C5)
net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started. The cause is graded High. (C6, C7)

1. [established] zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
2. [established] zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E20)
3. [established] net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (E33, E34)
4. [established] Both runs used the same reader code revision. (E19, E20)
5. [established] Line 16 of models/orders_stage.sql still reads net_cents. (E32)
6. [established] net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. This explains the failure of zephyr_stage_orders. (E31, E33, E34)
7. [established] zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started. (E23, E24, E25)

## How the failure travelled
1. **zephyr-orders-producer** deployed revision v2.14.0, 4 minutes before the failing run started. (E23, E24, E25)
2. **zephyr_raw_orders** changed shape: net_cents removed, net_amount_minor added (E33, E34, E22)
3. **zephyr_stage_orders** failed, the first component to fail (E20, E21)
4. **zephyr_publish_orders** was skipped (E13, E14)
5. **zephyr-sales-dashboard** has not received the batch that was due, where the alert was raised (D1, E8)

## Upstream of zephyr_stage_orders
- zephyr_raw_orders (table) changed shape: net_cents removed, net_amount_minor added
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
Target: {'file': 'zephyr-finance-models:models/orders_stage.sql', 'line': 16, 'revision': 'rev-zfm-77'}

## Rehearsal of the change
On made-up rows the recorded failure comes back, and with the change the query returns what it did before. (E32, E33, E34)
- Before the failure: runs and returns 4 rows
- As it failed: fails on a column that is not there: net_cents. On record: Unrecognized name: net_cents at [16:12]
- With the change: runs and returns 4 rows, the same as before
- The rows are made up. This checks query behavior on synthetic inputs. Business meaning is assessed separately against contracts.
- The schema records do not list every column, so these were taken from the query, with their types guessed: region, placed_at, status, channel, discount_code, tax_minor and 2 more.
- The query ran in a local engine that follows most, not all, of the rules of the warehouse.

Validation of the change: passed. On made-up rows the recorded failure comes back, and with the change the query returns what it did before.

## Conditions for this advice
23 of 25 hold. Policy: schema_contract 1.5.
- Settle before applying: Is models/orders_stage.sql still as this advice found it? no later change is on record up to the cutoff; the live state was not read. Needed: Confirm that models/orders_stage.sql still has the state shown here
- Settle before applying: Do consumers still read partitions written before the change? only a person can settle this before the change is carried out. Needed: Confirm whether older partitions must still be readable; if so, use a version-aware mapping

## Affected components
- zephyr_stage_orders: failed first; the advice is about this component
- zephyr-finance-extract: at risk while the batch is missing
- zephyr-sales-dashboard: already affected by the failure
- zephyr_publish_orders: reads what zephyr_stage_orders writes

## Who the proposed change would reach
It starts at zephyr_stage_orders.
- zephyr-finance-extract (extract, criticality critical): at risk; next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E15, E35, E36)
- zephyr-sales-dashboard (dashboard, criticality critical): hurt by the incident; delivery is past its deadline (E8, D1, E2, E3, E5, E6)
- zephyr_publish_orders (task, criticality unknown): not known; no record says how it is now (E14)
- zephyr_stage_orders (task, criticality standard): hurt by the incident; it failed for the affected batch (E20, E39)

## Look at before acting
- Which revision of models/orders_stage.sql is deployed now? Expected: rev-zfm-77, the revision of the failing run (E20, E32, E33, E34) Otherwise: Stop: the lines may differ, so the edit has to be worked out again from the deployed file.
- Does the output of zephyr_stage_orders already hold rows of the affected batch? Expected: No record that was read states it; the owner of zephyr_stage_orders has to. Otherwise: Do not rerun. Have the owner remove or complete the partial output first.

## Look at after acting
- What does net_amount_minor hold in the affected batch? Expected: integer, USD cents, no nulls, as contract ct-orders-214 says (E27) Otherwise: Take the edit back: the values do not mean what the reader needs. Keep the last verified output marked stale and do not release the batch.
- Do rows, keys and totals of the output match the source batch? Expected: one output row for each source row that passes the query's own filters, and no repeated key (E32) Otherwise: Keep the last verified output marked stale and do not release the batch.
- How does zephyr_stage_orders end for the affected batch? Expected: it succeeds, with one published output for the batch Otherwise: If reconciliation fails, withhold the new partition and keep the last verified output marked stale. Restore a compatible reader and producer together before retrying.

## Prerequisites
- The owner confirms that rev-zfm-77 is still the deployed revision
- Confirm that models/orders_stage.sql still has the state shown here
- Confirm whether older partitions must still be readable; if so, use a version-aware mapping

## Risks
- The change has not been tested against production data.
- Replaying the affected batch can duplicate or partially overwrite output; check the output for existing rows first.

## Validation
- Proposed check: confirm zephyr_stage_orders succeeds for the affected batch with the corrected line
- Proposed check: reconcile keys, duplicate keys, row counts, null rates and totals in USD cents against the same source batch and verify the output schema

## Stop conditions
- Stop if the deployed revision of models/orders_stage.sql is not rev-zfm-77: the lines may differ from those shown.
- Stop if zephyr_stage_orders fails again in a separate run of the affected batch, with this error or another one.
- Stop before the batch is released if a key is missing or repeated, or if totals in USD cents, row counts or a null rate do not match the source batch and no record explains the difference.

## Rollback
If reconciliation fails, withhold the new partition and keep the last verified output marked stale. Restore a compatible reader and producer together before retrying.

## Catch it next time
This check would have caught it at 08:56 UTC, 6 minutes before the failure, and stays quiet on 1 earlier reading.
- Check: Every column that models/orders_stage.sql reads from zephyr_raw_orders is still there, with the same type and null rule: currency, customer_ref, net_cents, order_id.
- When: before each release of zephyr-orders-producer
- 2026-12-14 08:30:10 UTC, quiet: zephyr_raw_orders has every column that the query reads (E33, E32)
- 2026-12-14 08:56:00 UTC, fires: net_cents is gone (E34, E32, E25)
- It was replayed over the records of this incident only. Tracer has not set it up anywhere.

## Challenge this fix (hypothetical, not a result)
Each case leaves out one source that was read and decides again. Nothing was read, run or changed.
- Without data contract version 2.14 of zephyr_raw_orders (E27): the cause stands (High confidence), the change would be withheld. Without the data contract version 2.14 of zephyr_raw_orders, the cause stands as before. Tracer would withhold the change: no contract in force establishes a replacement mapping for net_cents.
- Without code file models/orders_stage.sql at rev-zfm-77 (E32): the cause would need more evidence (Low confidence), the change would be withheld. Without the code file models/orders_stage.sql at rev-zfm-77, the records left no longer support the cause. Tracer would withhold the change: the run names revision rev-zfm-77, but models/orders_stage.sql was not read at that revision.
- Without change record v2.13.2 on zephyr-orders-producer (E28): the cause stands (High confidence), the change would still be proposed. Without the change record v2.13.2 on zephyr-orders-producer, the cause stands as before. The change does not depend on this record.
- Limit: Only records that this investigation had already read were weighed again; nothing was read, run or changed.
- Limit: It shows what the decision rests on. It does not show that the change will work in production.
- Limit: models/orders_stage.sql was read as plain SQL in the lines retrieved; templates and macros are not expanded.
- Limit: No record says whether older partitions are still read, or what contracts downstream consumers hold.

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
- net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (E33, E34)
- Both runs used the same reader code revision. (E19, E20)
- Line 16 of models/orders_stage.sql still reads net_cents. (E32)
- net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. This explains the failure of zephyr_stage_orders. (E31, E33, E34)
- zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started. (E23, E24, E25)
- zephyr-finance-extract at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E35, E36)
- zephyr-sales-dashboard affected delivery is past its deadline (D1, E2, E3, E5, E6, E7)

## Evidence that was available
2 alert, 9 task run, 1 repo file, 2 service log, 5 lineage edge, 5 asset catalog, 2 data contract, 1 warehouse job, 2 batch manifest, 1 delivery policy, 2 schema snapshot, 2 deployment event, 2 freshness sample, 2 consumer schedule, 1 maintenance window

## Missing evidence
- silent-failure baseline for zephyr_raw_orders: only 1 comparable points, need 7

## Records of this run
- Package: /api/v1/incidents/INC-01MB0H49VM4QAE8Z2XRTBWQ3SD/packages/1
- Trace: /api/v1/runs/run_01MB0H49VM4QAE8Z2XRTBWQ3SE/trace
- Usage: /api/v1/runs/run_01MB0H49VM4QAE8Z2XRTBWQ3SE/usage

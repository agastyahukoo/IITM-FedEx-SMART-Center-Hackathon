# Incident INC-01MAKRM4PW4MQY5233B0V9J1DT (revision 1)

## Decision
This revision asks for a decision on the proposed code change for zephyr_stage_orders, in models/orders_stage.sql.
- Failing component: zephyr_stage_orders
- Consequence: zephyr-sales-dashboard is affected: delivery is past its deadline. zephyr-finance-extract is at risk. (D1, E2, E3, E5)
- Cause confidence: **High** · Advice confidence: **Medium**
- Strongest objection: Nothing that was read speaks against this conclusion.
- First safety blocker: Confirm whether older partitions must still be readable; if so, use a version-aware mapping
- Open first: E26, warehouse job; the proposal rests on it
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
zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (C2)
net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. This explains the failure of zephyr_stage_orders. (C6)
zephyr-sales-dashboard affected delivery is past its deadline (C9)
zephyr-finance-extract at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (C8)
Both runs used the same reader code revision. (C4)

1. [established] zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
2. [established] zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E20)
3. [established] net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (E33, E34)
4. [established] Both runs used the same reader code revision. (E19, E20)
5. [established] Line 16 of models/orders_stage.sql still reads net_cents. (E32)
6. [established] net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. This explains the failure of zephyr_stage_orders. (E26, E33, E34)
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

## Affected components
- zephyr_stage_orders: failed first; the advice is about this component
- zephyr-finance-extract: at risk while the batch is missing
- zephyr-sales-dashboard: already affected by the failure
- zephyr_publish_orders: reads what zephyr_stage_orders writes

## Prerequisites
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

## AI contribution
The model (qwen3:4b-q4_K_M) helped as planner, diagnostician, adviser, narrator. It can order permitted checks, propose open hypotheses, add claims that the validator checks, lower the grade, choose and order the claims of the summary, and reword the advice; it cannot read sources, raise a grade, change a recommendation's status or state a fact that no validated claim states.
Reasoning: model.
- planner: used — ordered 5 of 10 permitted checks, changing the order; 0 proposed mechanisms kept open, 0 refused Effect: selected warehouse.job.get on zjob-0900-stage (rule rank 1); it ran first and returned E26; the published diagnosis cites it in C6. changed the order of permitted checks.
- diagnostician: used — 0 model claims kept, 0 rejected by the validator; its grade Medium was not used to lower High: it named no weakness and record Effect: no claim was added; its grade Medium was not used to lower High: it named no weakness and record.
- adviser: used — changed nothing: it repeated the rules' advice; type, target and status stay as the rules set them Effect: changed nothing: it repeated the rules' advice.
- narrator: used — 5 sentences kept, 0 discarded by the validator Effect: it chose and ordered 5 sentences of the summary; 5 in the words of the claims, 0 in its own words.

## Confirmed by the records
- zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
- zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E20)
- net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (E33, E34)
- Both runs used the same reader code revision. (E19, E20)
- Line 16 of models/orders_stage.sql still reads net_cents. (E32)
- net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. This explains the failure of zephyr_stage_orders. (E26, E33, E34)
- zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started. (E23, E24, E25)
- zephyr-finance-extract at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E35, E36)
- zephyr-sales-dashboard affected delivery is past its deadline (D1, E2, E3, E5, E6, E7)

## Evidence that was available
2 alert, 9 task run, 1 repo file, 2 service log, 5 lineage edge, 2 asset catalog, 2 data contract, 1 warehouse job, 2 batch manifest, 1 delivery policy, 2 schema snapshot, 2 deployment event, 2 freshness sample, 2 consumer schedule, 1 maintenance window

## Missing evidence
- silent-failure baseline for zephyr_raw_orders: only 1 comparable points, need 7

## Records of this run
- Package: /api/v1/incidents/INC-01MAKRM4PW4MQY5233B0V9J1DT/packages/1
- Trace: /api/v1/runs/run_01MAKRM4PW4MQY5233B0V9J1DV/trace
- Usage: /api/v1/runs/run_01MAKRM4PW4MQY5233B0V9J1DV/usage

# Incident INC-01MB0H4GB2VQJNV8370QYR68J4 (revision 1)

## Decision
This revision asks for a decision on the assessment of zephyr_stage_orders, without any proposed change.
- Failing component: zephyr_stage_orders
- Consequence: zephyr-sales-dashboard is affected: delivery is past its deadline. zephyr-finance-extract is at risk. (D1, E2, E3, E5)
- Cause confidence: **High** · Advice confidence: **nothing proposed**
- Strongest objection: Nothing that was read speaks against this conclusion.
- First safety blocker: Unit is not documented for the old field. Needed: The unit of net_cents and net_amount_minor, from the owner of zephyr_raw_orders (E27)
- Open first: E31, warehouse job; the cause rests on it
- Awaiting review. No change was applied.

## What broke
**zephyr_stage_orders** failed first, at 2026-12-14T09:02:05Z. Verdict: **RECOVERED** — policy violation verified (D1) and later recovered (E6)
Severity: **S2** — a critical consumer misses its deadline
- Criticality: zephyr-finance-extract counts as critical [raises it] (E35, E36)
- Affected dependencies: 3 components depend on zephyr_stage_orders. Of the reports and extracts among them, 1 confirmed affected and 1 at risk [raises it] (E9, E15, E16)
- Business impact: dashboard zephyr-sales-dashboard is affected, extract zephyr-finance-extract is at risk [raises it] (D1, E2, E3, E5, E6, E7)
- Data availability: the output of zephyr_stage_orders for batch 2026-12-14T09:00:00Z is missing [noted] (E21)
- Agreed deadline: the delivery deadline was missed by 15 minutes [raises it] (D1)
- Duration and extent: one batch so far, first seen at 2026-12-14T09:02:05Z, 33 minutes before the last record that was read [noted] (E21)

## Why
net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started.

## What should change
zephyr-finance-models:models/orders_stage.sql line 16 still reads net_cents, which zephyr_raw_orders no longer has, and it is not proven that net_amount_minor, documented as its replacement, means the same: unit, scale, null policy and currency are not documented for the old field; business metric definition, tax treatment, adjustments, refund treatment, gross versus net basis, grain, time basis, aggregation and currency conversion are not documented for the old field and the new field. No edit is proposed. Ask the owner of zephyr_raw_orders (team-orders) to document unit, scale, null policy, currency, business metric definition, tax treatment, adjustments, refund treatment, gross versus net basis, grain, time basis, aggregation, currency conversion in the contract of zephyr_raw_orders. (D1, E2, E5, E6, E7, E8)

Status: withheld_pending_evidence · No change applied
Withheld because the meaning of the replacement field is not proven equal to net_cents: unit, scale, null policy and currency are not documented for the old field; business metric definition, tax treatment, adjustments, refund treatment, gross versus net basis, grain, time basis, aggregation and currency conversion are not documented for the old field and the new field

## How sure
Cause grade: **High**; failure class: schema_contract. mechanism claim established · every link from trigger to symptom established

## Evidence chain
zephyr-sales-dashboard — delivery is 15 minutes past deadline (C1)
zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (C2)
net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (C3)
Both runs used the same reader code revision. (C4)
Line 16 of models/orders_stage.sql still reads net_cents. (C5)
net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started. The cause is graded High. (C6, C7)

1. [established] zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7, E8)
2. [established] zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E21)
3. [established] net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (E33, E34)
4. [established] Both runs used the same reader code revision. (E20, E21)
5. [established] Line 16 of models/orders_stage.sql still reads net_cents. (E32)
6. [established] net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. This explains the failure of zephyr_stage_orders. (E31, E33, E34)
7. [established] zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started. (E24, E25, E26)

## How the failure travelled
1. **zephyr-orders-producer** deployed revision v2.14.0, 4 minutes before the failing run started. (E24, E25, E26)
2. **zephyr_raw_orders** changed shape: net_cents removed, net_amount_minor added (E33, E34, E23)
3. **zephyr_stage_orders** failed, the first component to fail (E21, E22)
4. **zephyr_publish_orders** was skipped (E14, E15)
5. **zephyr-sales-dashboard** has not received the batch that was due, where the alert was raised (D1, E9)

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

## Conditions for this advice
4 of 17 hold. Policy: schema_contract 1.5.
- Blocks the proposal: Do both fields have the same unit? unit is not documented for the old field. (E27) Needed: The unit of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same scale? scale is not documented for the old field. (E27) Needed: The scale of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same null policy? null policy is not documented for the old field. (E27) Needed: The null policy of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same currency? currency is not documented for the old field. (E27) Needed: The currency of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same business metric definition? business metric definition is not documented for the old field and the new field. (E27) Needed: The business metric definition of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same tax treatment? tax treatment is not documented for the old field and the new field. (E27) Needed: The tax treatment of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same adjustments? adjustments is not documented for the old field and the new field. (E27) Needed: The adjustments of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same refund treatment? refund treatment is not documented for the old field and the new field. (E27) Needed: The refund treatment of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same gross versus net basis? gross versus net basis is not documented for the old field and the new field. (E27) Needed: The gross versus net basis of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same grain? grain is not documented for the old field and the new field. (E27) Needed: The grain of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same time basis? time basis is not documented for the old field and the new field. (E27) Needed: The time basis of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same aggregation? aggregation is not documented for the old field and the new field. (E27) Needed: The aggregation of net_cents and net_amount_minor, from the owner of zephyr_raw_orders
- Blocks the proposal: Do both fields have the same currency conversion? currency conversion is not documented for the old field and the new field. (E27) Needed: The currency conversion of net_cents and net_amount_minor, from the owner of zephyr_raw_orders

## Prerequisites
- The contract in force for the healthy batch defining net_cents, including unit, scale, null policy, currency, business metric definition, tax treatment, adjustments, refund treatment, gross versus net basis, grain, time basis, aggregation, currency conversion
- The contract in force for the failing batch defining the replacement of net_cents, including unit, scale, null policy, currency, business metric definition, tax treatment, adjustments, refund treatment, gross versus net basis, grain, time basis, aggregation, currency conversion

## Risks
- Guessing the edit can publish wrong values that no job reports as an error.

## Validation
- Proposed check: compare net_amount_minor with the value net_cents had for the same keys in the last good batch
- Proposed check: reconcile keys, duplicate keys, row counts, null rates and totals against the same source batch and verify the output schema

## Rollback
Keep the last verified output marked stale. Reassess when the requested records are available.

## Catch it next time
This check would have caught it at 08:56 UTC, 6 minutes before the failure, and stays quiet on 1 earlier reading.
- Check: Every column that models/orders_stage.sql reads from zephyr_raw_orders is still there, with the same type and null rule: currency, customer_ref, net_cents, order_id.
- When: before each release of zephyr-orders-producer
- 2026-12-14 08:30:10 UTC, quiet: zephyr_raw_orders has every column that the query reads (E33, E32)
- 2026-12-14 08:56:00 UTC, fires: net_cents is gone (E34, E32, E26)
- It was replayed over the records of this incident only. Tracer has not set it up anywhere.

## Challenge this fix (hypothetical, not a result)
Not available: no change is proposed, so there is no change to challenge

## AI contribution
The model did not take part in this run; every result comes from rules over the evidence.
Reasoning: rules only.
- planner: disabled — checks ordered by rules: identity resolution, separation of hypotheses, cost, name Effect: none; checks ordered by rules: identity resolution, separation of hypotheses, cost, name.
- diagnostician: disabled — claims and grade from rules only Effect: none; claims and grade from rules only.
- narrator: disabled — summary built from the validated claims by rules Effect: none; summary built from the validated claims by rules.

## Confirmed by the records
- zephyr-sales-dashboard — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7, E8)
- zephyr_stage_orders failed for batch 2026-12-14T09:00:00Z (E21)
- net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. (E33, E34)
- Both runs used the same reader code revision. (E20, E21)
- Line 16 of models/orders_stage.sql still reads net_cents. (E32)
- net_cents was removed from zephyr_raw_orders, which now has net_amount_minor. The failing work still asks for net_cents. zephyr_stage_orders reported: “Unrecognized name: net_cents at [16:12]”. This explains the failure of zephyr_stage_orders. (E31, E33, E34)
- zephyr-orders-producer deployed revision v2.14.0, 4 minutes before the failing run started. (E24, E25, E26)
- zephyr-finance-extract at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E35, E36)
- zephyr-sales-dashboard affected delivery is past its deadline (D1, E2, E3, E5, E6, E7)

## Evidence that was available
2 alert, 9 task run, 1 repo file, 2 service log, 5 lineage edge, 5 asset catalog, 1 data contract, 1 warehouse job, 2 batch manifest, 1 delivery policy, 2 schema snapshot, 2 deployment event, 3 freshness sample, 2 consumer schedule, 1 maintenance window

## Missing evidence
- silent-failure baseline for zephyr_raw_orders: only 1 comparable points, need 7

## Records of this run
- Package: /api/v1/incidents/INC-01MB0H4GB2VQJNV8370QYR68J4/packages/1
- Trace: /api/v1/runs/run_01MB0H4GB2VQJNV8370QYR68J5/trace
- Usage: /api/v1/runs/run_01MB0H4GB2VQJNV8370QYR68J5/usage

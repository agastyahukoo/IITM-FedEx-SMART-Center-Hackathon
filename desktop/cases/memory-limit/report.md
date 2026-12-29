# Incident INC-01MB0H4MSYPTBFQ4YQ35EFAMVX (revision 1)

## Decision
This revision asks for a decision on the proposed config change for basalt_shape_readings, in worker_memory_limit.
- Failing component: basalt_shape_readings
- Consequence: basalt-fleet-board is affected: delivery is past its deadline. basalt-telemetry-dump is at risk. (D1, E2, E3, E5)
- Cause confidence: **Medium** · Advice confidence: **Medium**
- Strongest objection: Could another cause fit (H28)? The input grew far beyond its usual size, and the workload ran out of a resource that had been enough before. It stays unresolved: the records that would settle it are not among those available to read.
- First safety blocker: Confirm that worker_memory_limit still has the state shown here
- Open first: E25, deployment event; the proposal rests on it
- Awaiting review. No change was applied.

## What broke
**basalt_shape_readings** failed first, at 2026-12-14T09:02:05Z. Verdict: **REAL** — verified policy violation: 15 min past the deadline for the 2026-12-14T09:00:00Z batch (D1)
Severity: **S2** — a critical consumer misses its deadline
- Criticality: basalt-fleet-board counts as critical [raises it] (D1, E2, E3, E5, E6, E7)
- Affected dependencies: 3 components depend on basalt_shape_readings. Of the reports and extracts among them, 1 confirmed affected and 1 at risk [raises it] (E8, E14, E15)
- Business impact: dashboard basalt-fleet-board is affected, extract basalt-telemetry-dump is at risk [raises it] (D1, E2, E3, E5, E6, E7)
- Data availability: the output of basalt_shape_readings for batch 2026-12-14T09:00:00Z is missing [noted] (E20)
- Agreed deadline: the delivery deadline was missed by 15 minutes [raises it] (D1)
- Duration and extent: one batch so far, first seen at 2026-12-14T09:02:05Z, 33 minutes before the last record that was read [noted] (E20)

## Why
The error matches the changed setting: the new value 2Gi of worker_memory_limit appears in the failure. basalt_shape_readings reported: “Out of memory: worker killed (OOM) at the 2Gi limit while shaping the batch”. Change dep-4510 set worker_memory_limit on basalt_readings_chain from 8Gi to 2Gi, 10 minutes before the failing run started.

## What should change
Set worker_memory_limit on basalt_readings_chain back to 8Gi (revision cfg-12, before change dep-4510); it was changed from 8Gi to 2Gi before the failure. (D1, E2, E5, E6, E7, E20)

**PROPOSED, NOT APPLIED** · basalt_readings_chain

```diff
- worker_memory_limit: 2Gi
+ worker_memory_limit: 8Gi
```

Status: proposed_not_applied · No change applied

## How sure
Cause grade: **Medium**; failure class: infra_config. rival H28 is unresolved
Still open: Could another cause fit (H28)? The input grew far beyond its usual size, and the workload ran out of a resource that had been enough before. It stays unresolved: the records that would settle it are not among those available to read.

## Evidence chain
basalt-fleet-board — delivery is 15 minutes past deadline (C1)
basalt_shape_readings failed for batch 2026-12-14T09:00:00Z (C2)
The error matches the changed setting: the new value 2Gi of worker_memory_limit appears in the failure. basalt_shape_readings reported: “Out of memory: worker killed (OOM) at the 2Gi limit while shaping the batch”. This explains the failure of basalt_shape_readings. (C3)
Change dep-4510 set worker_memory_limit on basalt_readings_chain from 8Gi to 2Gi, 10 minutes before the failing run started. (C4)
The cause is graded Medium. (C3, C4)

1. [established] basalt-fleet-board — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
2. [established] basalt_shape_readings failed for batch 2026-12-14T09:00:00Z (E20)
3. [established] The error matches the changed setting: the new value 2Gi of worker_memory_limit appears in the failure. basalt_shape_readings reported: “Out of memory: worker killed (OOM) at the 2Gi limit while shaping the batch”. This explains the failure of basalt_shape_readings. (E20)
4. [established] Change dep-4510 set worker_memory_limit on basalt_readings_chain from 8Gi to 2Gi, 10 minutes before the failing run started. (E25)

## How the failure travelled
1. **basalt_readings_chain** Change dep-4510 set worker_memory_limit on basalt_readings_chain from 8Gi to 2Gi, 10 minutes before the failing run started. (E25)
2. **basalt_shape_readings** failed, the first component to fail (E20)
3. **basalt_push_readings** was skipped (E13, E14)
4. **basalt-fleet-board** has not received the batch that was due, where the alert was raised (D1, E8)

## Upstream of basalt_shape_readings
- basalt_sensor_feed (table) received all 12 parts of this batch
- basalt-sensor-hub (service) has no recorded state for this batch

## Downstream of basalt_shape_readings
- basalt_push_readings (task) was skipped
- basalt-fleet-board (dashboard) has not received the batch that was due
- basalt-telemetry-dump (extract) is at risk: next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure

## Impact
- basalt-fleet-board: confirmed_affected — delivery is past its deadline
- basalt-telemetry-dump: at_risk — next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure

## Recommendation
Review decision: awaiting_review
Target: basalt_shape_readings

Validation of the change: inapplicable. Only a change to a query can be tried on made-up rows.

## Conditions for this advice
6 of 8 hold. Policy: infra_config 1.2.
- Settle before applying: Is worker_memory_limit still as this advice found it? no later change is on record up to the cutoff; the live state was not read. Needed: Confirm that worker_memory_limit still has the state shown here
- Settle before applying: Does the value work on a limited deployment? only a person can settle this before the change is carried out. Needed: Apply the value to one limited deployment first and check it there

## Affected components
- basalt_shape_readings: failed first; the advice is about this component
- basalt-fleet-board: already affected by the failure
- basalt-telemetry-dump: at risk while the batch is missing
- basalt_push_readings: reads what basalt_shape_readings writes

## Who the proposed change would reach
It starts at basalt_push_readings, basalt_shape_readings.
- basalt-fleet-board (dashboard, criticality critical): hurt by the incident; delivery is past its deadline (E8, D1, E2, E3, E5, E6)
- basalt-telemetry-dump (extract, criticality critical): at risk; next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E15, E31, E32)
- basalt_push_readings (task, criticality unknown): not known; no record says how it is now
- basalt_shape_readings (task, criticality standard): hurt by the incident; it failed for the affected batch (E20, E35)

## Look at before acting
- What is worker_memory_limit on basalt_readings_chain now? Expected: 2Gi (E25) Otherwise: Stop: someone changed it since, so this advice starts from a state that no longer exists.
- Does the output of basalt_shape_readings already hold rows of the affected batch? Expected: No record that was read states it; the owner of basalt_shape_readings has to. Otherwise: Do not rerun. Have the owner remove or complete the partial output first.

## Look at after acting
- What is worker_memory_limit on basalt_readings_chain after the change? Expected: 8Gi, the value in effect when run sched-0830 succeeded (E25, E19) Otherwise: Stop the rollout, hold publication and escalate; no other value is supported by a healthy run.
- How does basalt_shape_readings end for the affected batch? Expected: it succeeds, with one published output for the batch Otherwise: If basalt_shape_readings fails with a different error, keep worker_memory_limit at 8Gi, hold publication, keep the last verified output marked stale and investigate the new error. If the change itself raises the memory use or the cost of basalt_shape_readings beyond what team-data-platform accepts, stop the limited rollout and ask team-data-platform to choose a safe value; no record that was read sets that limit. 2Gi is the value that preceded this failure, so it is not a safe fallback.

## Prerequisites
- Confirm with the owner that change dep-4510 has no purpose that must be kept
- Confirm that worker_memory_limit still has the state shown here
- Apply the value to one limited deployment first and check it there

## Risks
- The change has not been tested against production data.
- Raising the setting again can change cost or capacity; apply it first to a limited deployment.

## Validation
- Proposed check: confirm worker_memory_limit on basalt_readings_chain is 8Gi and that basalt_shape_readings succeeds for the affected batch

## Stop conditions
- Stop if worker_memory_limit on basalt_readings_chain no longer has the value this advice starts from: someone has changed it since.
- Stop if basalt_shape_readings fails again in a separate run of the affected batch, with this error or another one.
- Stop before the batch is released if a key is missing or repeated, or if totals, row counts or a null rate do not match the source batch and no record explains the difference.

## Rollback
If basalt_shape_readings fails with a different error, keep worker_memory_limit at 8Gi, hold publication, keep the last verified output marked stale and investigate the new error. If the change itself raises the memory use or the cost of basalt_shape_readings beyond what team-data-platform accepts, stop the limited rollout and ask team-data-platform to choose a safe value; no record that was read sets that limit. 2Gi is the value that preceded this failure, so it is not a safe fallback.

## Catch it next time
This check would have caught it at 08:50 UTC, 12 minutes before the failure.
- Check: One trial run of basalt_shape_readings succeeds with the change before the change goes live.
- When: on each change to the settings, code or libraries of basalt_readings_chain
- 2026-12-14 08:50:00 UTC, fires: worker_memory_limit set to 2Gi: run sched-0900, the first after it, failed (E25, E20)
- No earlier normal reading is on record, so it is not known how often this check would raise a false alarm.
- It takes a trial run to fail in the way the scheduled run did.
- It was replayed over the records of this incident only. Tracer has not set it up anywhere.

## Challenge this fix (hypothetical, not a result)
Each case leaves out one source that was read and decides again. Nothing was read, run or changed.
- Without change record worker_memory_limit on basalt_readings_chain (E25): the cause would need more evidence (Low confidence), the change would be withheld. Without the change record worker_memory_limit on basalt_readings_chain, the records left no longer support the cause. Tracer would withhold the change: no mechanism claim stands on the records read.
- Without freshness sample basalt-fleet-board:2026-12-14T09:30:00Z (E5): the cause stands (Medium confidence), the change would still be proposed. Without the freshness sample basalt-fleet-board:2026-12-14T09:30:00Z, the cause stands as before. Other sources still meet every condition for the change.
- Without change record v12.0.3 on basalt-sensor-hub (E26): the cause stands (Medium confidence), the change would still be proposed. Without the change record v12.0.3 on basalt-sensor-hub, the cause stands as before. The change does not depend on this record.
- Limit: Only records that this investigation had already read were weighed again; nothing was read, run or changed.
- Limit: It shows what the decision rests on. It does not show that the change will work in production.
- Limit: The value of worker_memory_limit in use now was not read; the change records stop at the cutoff.

## AI contribution
The model did not take part in this run; every result comes from rules over the evidence.
Reasoning: rules only.
- planner: disabled — checks ordered by rules: identity resolution, separation of hypotheses, cost, name Effect: none; checks ordered by rules: identity resolution, separation of hypotheses, cost, name.
- diagnostician: disabled — claims and grade from rules only Effect: none; claims and grade from rules only.
- adviser: disabled — recommendation worded by rules Effect: none; recommendation worded by rules.
- narrator: disabled — summary built from the validated claims by rules Effect: none; summary built from the validated claims by rules.

## Confirmed by the records
- basalt-fleet-board — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
- basalt_shape_readings failed for batch 2026-12-14T09:00:00Z (E20)
- The error matches the changed setting: the new value 2Gi of worker_memory_limit appears in the failure. basalt_shape_readings reported: “Out of memory: worker killed (OOM) at the 2Gi limit while shaping the batch”. This explains the failure of basalt_shape_readings. (E20)
- Change dep-4510 set worker_memory_limit on basalt_readings_chain from 8Gi to 2Gi, 10 minutes before the failing run started. (E25)
- basalt-fleet-board affected delivery is past its deadline (D1, E2, E3, E5, E6, E7)
- basalt-telemetry-dump at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E31, E32)

## Evidence that was available
2 alert, 9 task run, 2 service log, 5 lineage edge, 5 asset catalog, 2 batch manifest, 1 delivery policy, 2 schema snapshot, 2 deployment event, 2 freshness sample, 2 consumer schedule, 1 maintenance window

## Missing evidence
- silent-failure baseline for basalt_sensor_feed: only 1 comparable points, need 7

## Records of this run
- Package: /api/v1/incidents/INC-01MB0H4MSYPTBFQ4YQ35EFAMVX/packages/1
- Trace: /api/v1/runs/run_01MB0H4MSYPTBFQ4YQ35EFAMVY/trace
- Usage: /api/v1/runs/run_01MB0H4MSYPTBFQ4YQ35EFAMVY/usage

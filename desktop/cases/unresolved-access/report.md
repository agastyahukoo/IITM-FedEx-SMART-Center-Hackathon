# Incident INC-01MB0H4DJCB53PHMPCF7AGFNDN (revision 1)

## Decision
This revision asks for a decision on the assessment of orchid_normalise_bookings, without any proposed change.
- Failing component: orchid_normalise_bookings
- Consequence: orchid-demand-view is affected: delivery is past its deadline. orchid-billing-feed is at risk. (D1, E2, E3, E5)
- Cause confidence: **Medium** · Advice confidence: **nothing proposed**
- Strongest objection: Could another cause fit (H9)? The failing operation was denied by authorisation, and an identity or entitlement change preceded it. It stays unresolved: the records that would settle it are not among those available to read.
- First safety blocker: No recorded entitlement change matches the denied access to orchid_booking_events; the audit log for orchid_booking_events is needed
- Open first: E20, task run; the cause rests on it
- Awaiting review. No change was applied.

## What broke
**orchid_normalise_bookings** failed first, at 2026-12-14T09:02:05Z. Verdict: **REAL** — verified policy violation: 15 min past the deadline for the 2026-12-14T09:00:00Z batch (D1)
Severity: **S2** — a critical consumer misses its deadline
- Criticality: orchid-billing-feed counts as critical [raises it] (E29, E30)
- Affected dependencies: 3 components depend on orchid_normalise_bookings. Of the reports and extracts among them, 1 confirmed affected and 1 at risk [raises it] (E8, E14, E15)
- Business impact: dashboard orchid-demand-view is affected, extract orchid-billing-feed is at risk [raises it] (D1, E2, E3, E5, E6, E7)
- Data availability: the output of orchid_normalise_bookings for batch 2026-12-14T09:00:00Z is missing [noted] (E20)
- Agreed deadline: the delivery deadline was missed by 15 minutes [raises it] (D1)
- Duration and extent: one batch so far, first seen at 2026-12-14T09:02:05Z, 33 minutes before the last record that was read [noted] (E20)

## Why
The failing operation was denied by authorisation. orchid_normalise_bookings reported: “Access Denied: permission bigquery.tables.getData denied on table orchid_booking_events for identity sa-orchid-ingest”. Not established that an identity or entitlement change preceded the failure: no change records were read.

## What should change
Access to orchid_booking_events for bigquery.tables.getData was denied when orchid_normalise_bookings ran as sa-orchid-ingest. No recorded entitlement change matches this denial. Request the access audit log for orchid_booking_events covering the failure window before any permission change. (D1, E2, E5, E6, E7, E20)

Status: withheld_pending_evidence · No change applied
Withheld because no recorded entitlement change matches the denied access to orchid_booking_events; the audit log for orchid_booking_events is needed

## How sure
Cause grade: **Medium**; failure class: auth_permissions. rival H9 is unresolved
Still open: Could another cause fit (H9)? The failing operation was denied by authorisation, and an identity or entitlement change preceded it. It stays unresolved: the records that would settle it are not among those available to read.

## Evidence chain
orchid-demand-view — delivery is 15 minutes past deadline (C1)
orchid_normalise_bookings failed for batch 2026-12-14T09:00:00Z (C2)
The failing operation was denied by authorisation. orchid_normalise_bookings reported: “Access Denied: permission bigquery.tables.getData denied on table orchid_booking_events for identity sa-orchid-ingest”. This explains the failure of orchid_normalise_bookings. (C3)
The failing operation was denied by authorisation. orchid_normalise_bookings reported: “Access Denied: permission bigquery.tables.getData denied on table orchid_booking_events for identity sa-orchid-ingest”. Not established that an identity or entitlement change preceded the failure: no change records were read. The cause is graded Medium. (C3)

1. [established] orchid-demand-view — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
2. [established] orchid_normalise_bookings failed for batch 2026-12-14T09:00:00Z (E20)
3. [established] The failing operation was denied by authorisation. orchid_normalise_bookings reported: “Access Denied: permission bigquery.tables.getData denied on table orchid_booking_events for identity sa-orchid-ingest”. This explains the failure of orchid_normalise_bookings. (E20)

## How the failure travelled
1. **orchid_normalise_bookings** failed, the first component to fail (E20)
2. **orchid_release_bookings** was skipped (E13, E14)
3. **orchid-demand-view** has not received the batch that was due, where the alert was raised (D1, E8)

## Upstream of orchid_normalise_bookings
- orchid_booking_events (table) received all 12 parts of this batch
- orchid-booking-gateway (service) has no recorded state for this batch

## Downstream of orchid_normalise_bookings
- orchid_release_bookings (task) was skipped
- orchid-billing-feed (extract) is at risk: next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure
- orchid-demand-view (dashboard) has not received the batch that was due

## Impact
- orchid-billing-feed: at_risk — next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure
- orchid-demand-view: confirmed_affected — delivery is past its deadline

## Recommendation
Review decision: awaiting_review
Target: orchid_normalise_bookings

## Conditions for this advice
1 of 1 hold. Policy: auth_permissions 1.2.

## Prerequisites
- no recorded entitlement change matches the denied access to orchid_booking_events; the audit log for orchid_booking_events is needed

## Risks
- The change has not been tested against production data.

## Validation
- Proposed check: read the access audit log for orchid_booking_events between the last healthy run and the failure

## Rollback
Keep the last verified output marked stale. Reassess when the requested records are available.

## Challenge this fix (hypothetical, not a result)
Not available: no change is proposed, so there is no change to challenge

## AI contribution
The model did not take part in this run; every result comes from rules over the evidence.
Reasoning: rules only.
- planner: disabled — checks ordered by rules: identity resolution, separation of hypotheses, cost, name Effect: none; checks ordered by rules: identity resolution, separation of hypotheses, cost, name.
- diagnostician: disabled — claims and grade from rules only Effect: none; claims and grade from rules only.
- narrator: disabled — summary built from the validated claims by rules Effect: none; summary built from the validated claims by rules.

## Confirmed by the records
- orchid-demand-view — delivery is 15 minutes past deadline (D1, E2, E5, E6, E7)
- orchid_normalise_bookings failed for batch 2026-12-14T09:00:00Z (E20)
- The failing operation was denied by authorisation. orchid_normalise_bookings reported: “Access Denied: permission bigquery.tables.getData denied on table orchid_booking_events for identity sa-orchid-ingest”. This explains the failure of orchid_normalise_bookings. (E20)
- orchid-billing-feed at_risk next scheduled run at 2026-12-14T10:00:00Z will read data downstream of the failure (E29, E30)
- orchid-demand-view affected delivery is past its deadline (D1, E2, E3, E5, E6, E7)

## Evidence that was available
2 alert, 9 task run, 2 service log, 5 lineage edge, 5 asset catalog, 2 batch manifest, 1 delivery policy, 2 schema snapshot, 2 freshness sample, 2 consumer schedule, 1 maintenance window

## Missing evidence
- silent-failure baseline for orchid_booking_events: only 1 comparable points, need 7

## Records of this run
- Package: /api/v1/incidents/INC-01MB0H4DJCB53PHMPCF7AGFNDN/packages/1
- Trace: /api/v1/runs/run_01MB0H4DJCB53PHMPCF7AGFNDP/trace
- Usage: /api/v1/runs/run_01MB0H4DJCB53PHMPCF7AGFNDP/usage

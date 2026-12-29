# Incident INC-01MB0HSPYFSW3NK1ZVN9WFKBRH (revision 1)

## Decision
This revision asks for a decision on the proposed code change for clean_settlement_wicker, in models/clean_settlement_wicker.sql.
- Failing component: clean_settlement_wicker
- Consequence: settlement-wicker-overview is at risk: next scheduled run at 2026-10-25T13:00:00Z will read data downstream of the failure. 1 more is at risk. (E59, E61)
- Cause confidence: **Medium** · Advice confidence: **Medium**
- Strongest objection: Could another cause fit (H43)? The output became abnormal while the input stayed normal, and a release had changed the transformation. It stays unresolved: the records that would settle it are not among those available to read.
- First safety blocker: Confirm that models/clean_settlement_wicker.sql still has the state shown here
- Open first: E54, repo file; the proposal rests on it
- Awaiting review. No change was applied.

## What broke
**clean_settlement_wicker** failed first, at 2026-10-25T12:11:00Z. Verdict: **REAL** — required task failed for the 2026-10-25T12:00:00Z batch (E12)
Severity: **S3** — verified failure threatens a deadline that has not yet passed
- Criticality: settlement-wicker-overview counts as critical [raises it] (E59, E61)
- Affected dependencies: 3 components depend on clean_settlement_wicker. Of the reports and extracts among them, 2 at risk [raises it] (E14, E56, E57)
- Business impact: extract settlement-wicker-dispatch-file is at risk, dashboard settlement-wicker-overview is at risk [noted] (E58, E60, E59, E61)
- Data availability: the output of clean_settlement_wicker for batch 2026-10-25T12:00:00Z is missing [noted] (E12)
- Agreed deadline: settlement-wicker-dispatch-file is due next, at 2026-10-25T23:00:00Z [noted] (E58, E60)
- Duration and extent: one batch so far, first seen at 2026-10-25T12:11:00Z, 34 minutes before the last record that was read [noted] (E12)

## Why
The failure reports an error in the query itself. clean_settlement_wicker reported: “SQL compilation error: error line 4 at position 6 invalid identifier 'SRC.GROSS_KG_TOTAL'”. wicker.settlement.nightly deployed revision 3ce991f2 (previously d81b2c9d), changing models/clean_settlement_wicker.sql, 34 minutes before the failing run started.

## What should change
Put back the lines of models/clean_settlement_wicker.sql that revision 3ce991f2 changed; revision d81b2c9d was the last to succeed. clean_settlement_wicker then failed with "SQL compilation error: error line 4 at position 6 invalid identifier 'SRC.GROSS_KG_TOTAL'". (E11, E12, E26, E53, E54, E55)

**PROPOSED, NOT APPLIED** · warehouse-wicker · models/clean_settlement_wicker.sql · line 4

```diff
--- a/models/clean_settlement_wicker.sql
+++ b/models/clean_settlement_wicker.sql
@@ -1,7 +1,7 @@
 select
   src.id,
   src.status,
-  src.gross_kg_total,
+  src.gross_kg,
   src.updated_at
 from settlement_wicker_l1 as src
 where src.status <> 'void'
```

Status: proposed_not_applied · No change applied

## How sure
Cause grade: **Medium**; failure class: sql_transformation. at least one causal link is inferred, not established · rival H43 is unresolved
Still open: Could another cause fit (H43)? The output became abnormal while the input stayed normal, and a release had changed the transformation. It stays unresolved: the records that would settle it are not among those available to read.

## Evidence chain
clean_settlement_wicker failed for batch 2026-10-25T12:00:00Z (C1)
The failure reports an error in the query itself. clean_settlement_wicker reported: “SQL compilation error: error line 4 at position 6 invalid identifier 'SRC.GROSS_KG_TOTAL'”. This explains the failure of clean_settlement_wicker. (C3)
Inferred, not fully verified: Revision 3ce991f2 changed models/clean_settlement_wicker.sql at line 4. (C2)
wicker.settlement.nightly deployed revision 3ce991f2 (previously d81b2c9d), changing models/clean_settlement_wicker.sql, 34 minutes before the failing run started. (C4)
settlement-wicker-dispatch-file at_risk next scheduled run at 2026-10-25T23:00:00Z will read data downstream of the failure. settlement-wicker-overview at_risk next scheduled run at 2026-10-25T13:00:00Z will read data downstream of the failure. (C5, C6)

1. [established] clean_settlement_wicker failed for batch 2026-10-25T12:00:00Z (E12)
2. [inferred] Revision 3ce991f2 changed models/clean_settlement_wicker.sql at line 4. (E54, E55)
3. [established] The failure reports an error in the query itself. clean_settlement_wicker reported: “SQL compilation error: error line 4 at position 6 invalid identifier 'SRC.GROSS_KG_TOTAL'”. This explains the failure of clean_settlement_wicker. (E12, E53)
4. [established] wicker.settlement.nightly deployed revision 3ce991f2 (previously d81b2c9d), changing models/clean_settlement_wicker.sql, 34 minutes before the failing run started. (E11, E12, E26)

## How the failure travelled
1. **wicker.settlement.nightly** deployed revision 3ce991f2 (previously d81b2c9d), changing models/clean_settlement_wicker.sql, 34 minutes before the failing run started. (E11, E12, E26)
2. **clean_settlement_wicker** failed, the first component to fail, where the alert was raised (E12)

## Upstream of clean_settlement_wicker
- settlement_wicker_l1 (table) has no recorded state for this batch
- load_settlement_wicker (task) succeeded
- landing_settlement_wicker (table) has no recorded state for this batch
- settlement-gateway-wicker (service) has no recorded state for this batch

## Downstream of clean_settlement_wicker
- settlement_wicker_l2 (table) has no recorded state for this batch
- settlement-wicker-dispatch-file (extract) is at risk: next scheduled run at 2026-10-25T23:00:00Z will read data downstream of the failure
- settlement-wicker-overview (dashboard) is at risk: next scheduled run at 2026-10-25T13:00:00Z will read data downstream of the failure

## Impact
- settlement-wicker-dispatch-file: at_risk — next scheduled run at 2026-10-25T23:00:00Z will read data downstream of the failure
- settlement-wicker-overview: at_risk — next scheduled run at 2026-10-25T13:00:00Z will read data downstream of the failure

## Recommendation
Review decision: awaiting_review
Target: {'file': 'warehouse-wicker:models/clean_settlement_wicker.sql', 'line': 4, 'revision': '3ce991f2'}

## Rehearsal of the change
On made-up rows the recorded failure comes back, and with the change the query returns what it did before. (E54, E55)
- Before the failure: runs and returns 6 rows
- As it failed: fails on a column that is not there: gross_kg_total. On record: SQL compilation error: error line 4 at position 6 invalid identifier 'SRC.GROSS_KG_TOTAL'
- With the change: runs and returns 6 rows, the same as before
- The rows are made up. This checks query behavior on synthetic inputs. Business meaning is assessed separately against contracts.
- No schema of the table was read, so these were taken from the query, with their types guessed: id, status, gross_kg, updated_at.
- The query ran in a local engine that follows most, not all, of the rules of the warehouse.

Validation of the change: passed. On made-up rows the recorded failure comes back, and with the change the query returns what it did before.

## Conditions for this advice
7 of 9 hold. Policy: sql_transformation 1.3.
- Settle before applying: Is models/clean_settlement_wicker.sql still as this advice found it? no later change is on record up to the cutoff; the live state was not read. Needed: Confirm that models/clean_settlement_wicker.sql still has the state shown here
- Settle before applying: Does the edited query give the known totals and unique keys for a good batch? only a person can settle this before the change is carried out. Needed: Run the edited query on one known good batch and compare its totals and keys with the published ones

## Affected components
- clean_settlement_wicker: failed first; the advice is about this component
- settlement-wicker-dispatch-file: at risk while the batch is missing
- settlement-wicker-overview: at risk while the batch is missing
- settlement_wicker_l2: reads what clean_settlement_wicker writes

## Who the proposed change would reach
It starts at clean_settlement_wicker.
- settlement-wicker-overview (dashboard, criticality critical): at risk; next scheduled run at 2026-10-25T13:00:00Z will read data downstream of the failure (E56, E59, E61)
- settlement_wicker_l2 (table, criticality unknown): not known; no record says how it is now (E14)
- settlement-wicker-dispatch-file (extract, criticality standard): at risk; next scheduled run at 2026-10-25T23:00:00Z will read data downstream of the failure (E57, E58, E60)
- clean_settlement_wicker (task, criticality standard): hurt by the incident; it failed for the affected batch (E12, E2)

## Look at before acting
- Which revision of models/clean_settlement_wicker.sql is deployed now? Expected: 3ce991f2, the revision of the failing run (E12, E54, E55) Otherwise: Stop: the lines may differ, so the edit has to be worked out again from the deployed file.
- How much of requests_per_minute of settlement-gateway-wicker is used? Expected: below the limit of 1200; it was 343 when sampled (E51) Otherwise: Wait for the quota to reset, or escalate if it does not reset before the next batch is due.
- Does the output of clean_settlement_wicker already hold rows of the affected batch? Expected: No record that was read states it; the owner of clean_settlement_wicker has to. Otherwise: Do not rerun. Have the owner remove or complete the partial output first.

## Look at after acting
- Do rows, keys and totals of the output match the source batch? Expected: one output row for each source row that passes the query's own filters, and no repeated key (E54) Otherwise: Keep the last verified output marked stale and do not release the batch.
- How does clean_settlement_wicker end for the affected batch? Expected: it succeeds, with one published output for the batch Otherwise: If clean_settlement_wicker fails with a different error, keep the earlier lines, hold publication, keep the last verified output marked stale and investigate the new error. If the same error comes back, revision 3ce991f2 was not the cause: stop, and ask the owner of clean_settlement_wicker (team-platform) before it is applied again.
- What is the null rate of gross_kg of settlement_wicker_l1 for the affected batch? Expected: 0.0014 to 0.0037, the range of the 9 earlier batches that were read (E41, E43, E45, E47) Otherwise: Outside that range, ask the owner whether the difference is real before the batch is released.
- What is the row count of settlement_wicker_l1 for the affected batch? Expected: 10002 to 10139, the range of the 9 earlier batches that were read (E40, E42, E44, E46) Otherwise: Outside that range, ask the owner whether the difference is real before the batch is released.

## Prerequisites
- Confirm that models/clean_settlement_wicker.sql still has the state shown here
- Confirm with the author of revision 3ce991f2 what it was meant to do, so that part can be kept
- Run the edited query on one known good batch and compare its totals and keys with the published ones

## Risks
- The change has not been tested against production data.
- Undoing these lines also removes any correction they carried.

## Validation
- Proposed check: confirm clean_settlement_wicker succeeds for the affected batch with the earlier lines
- Proposed check: compare row counts and totals with the previous healthy batch

## Stop conditions
- Stop if the deployed revision of models/clean_settlement_wicker.sql is not 3ce991f2: the lines may differ from those shown.
- Stop if clean_settlement_wicker fails again in a separate run of the affected batch, with this error or another one.
- Stop before the batch is released if a key is missing or repeated, or if totals, row counts or a null rate do not match the source batch and no record explains the difference.

## Rollback
If clean_settlement_wicker fails with a different error, keep the earlier lines, hold publication, keep the last verified output marked stale and investigate the new error. If the same error comes back, revision 3ce991f2 was not the cause: stop, and ask the owner of clean_settlement_wicker (team-platform) before it is applied again.

## Catch it next time
This check would have caught it at 11:34 UTC, 37 minutes before the failure, and stays quiet on 1 earlier reading.
- Check: models/clean_settlement_wicker.sql runs on made-up rows in tables that have the present columns.
- When: before a revision of models/clean_settlement_wicker.sql is released
- 2026-10-25 11:08:00 UTC, quiet: revision d81b2c9d runs on made-up rows (E55)
- 2026-10-25 11:34:00 UTC, fires: revision 3ce991f2 fails on a column that is not there: gross_kg_total (E54, E26)
- It was replayed over the records of this incident only. Tracer has not set it up anywhere.

## Challenge this fix (hypothetical, not a result)
Each case leaves out one source that was read and decides again. Nothing was read, run or changed.
- Without code file models/clean_settlement_wicker.sql at 3ce991f2 (E54): the cause would need more evidence (Low confidence), the change would be withheld. Without the code file models/clean_settlement_wicker.sql at 3ce991f2, the records left no longer support the cause. Tracer would withhold the change: the run names revision 3ce991f2, but models/clean_settlement_wicker.sql was not read at that revision.
- Without change record 3ce991f2 on wicker.settlement.nightly (E26): the cause stands (Medium confidence), the change would still be proposed. Without the change record 3ce991f2 on wicker.settlement.nightly, the cause stands as before. Other sources still meet every condition for the change.
- Without change record d81b2c9d on wicker.settlement.nightly (E52): the cause stands (Medium confidence), the change would still be proposed. Without the change record d81b2c9d on wicker.settlement.nightly, the cause stands as before. The change does not depend on this record.
- Limit: Only records that this investigation had already read were weighed again; nothing was read, run or changed.
- Limit: It shows what the decision rests on. It does not show that the change will work in production.

## AI contribution
The model (qwen3:8b-q4_K_M) helped as planner, diagnostician, adviser, narrator. It can order permitted checks, choose one further check when new records contradict the explanation, propose open hypotheses, add claims that the validator checks, lower the grade, choose and order the claims of the summary, reword the advice and name its weakest premise; it cannot read sources, raise a grade, change a recommendation's status without a record that the rules verify, or state a fact that no validated claim states.
Reasoning: model.
- planner: used — ordered 5 of 13 permitted checks, changing the order; 0 proposed mechanisms kept open, 0 refused Effect: selected logs.query on settlement-gateway-wicker (rule rank 7); it ran first and returned E29; the diagnosis does not cite it. changed the order of permitted checks. Asked again because E12 speaks against reader_references_absent_name: it chose warehouse.schema.get on settlement_wicker_l1; unsettled: the read did not show whether a field present in the healthy input is absent from the failing input; reader_references_absent_name went from weakened to open; the rules would have made this read in the same round, as number 3.
- diagnostician: used — 0 model claims kept, 0 rejected by the validator; its grade Medium matched the rule grade Medium Effect: no claim was added; its grade Medium matched the rule grade Medium.
- adviser: used — reworded the action; type, target and status stay as the rules set them Effect: reworded the action.
- narrator: used — 5 sentences kept, 0 discarded by the validator Effect: it chose and ordered 5 sentences of the summary; 5 in the words of the claims, 0 in its own words.

## Confirmed by the records
- clean_settlement_wicker failed for batch 2026-10-25T12:00:00Z (E12)
- The failure reports an error in the query itself. clean_settlement_wicker reported: “SQL compilation error: error line 4 at position 6 invalid identifier 'SRC.GROSS_KG_TOTAL'”. This explains the failure of clean_settlement_wicker. (E12, E53)
- wicker.settlement.nightly deployed revision 3ce991f2 (previously d81b2c9d), changing models/clean_settlement_wicker.sql, 34 minutes before the failing run started. (E11, E12, E26)
- settlement-wicker-dispatch-file at_risk next scheduled run at 2026-10-25T23:00:00Z will read data downstream of the failure (E58, E60)
- settlement-wicker-overview at_risk next scheduled run at 2026-10-25T13:00:00Z will read data downstream of the failure (E59, E61)

## Inferred, not confirmed
- Revision 3ce991f2 changed models/clean_settlement_wicker.sql at line 4. (E54, E55)

## Evidence that was available
1 alert, 20 task run, 2 repo file, 1 quota usage, 1 service log, 7 lineage edge, 5 asset catalog, 20 metric sample, 1 warehouse job, 3 deployment event, 2 consumer schedule

## Records of this run
- Package: /api/v1/incidents/INC-01MB0HSPYFSW3NK1ZVN9WFKBRH/packages/1
- Trace: /api/v1/runs/run_01MB0HSPYFSW3NK1ZVN9WFKBRJ/trace
- Usage: /api/v1/runs/run_01MB0HSPYFSW3NK1ZVN9WFKBRJ/usage

# Pilot

The pilot compares analysts who work alone with analysts who also get Tracer's report, on past incidents whose cause is known to others. No pilot has been run, so there are no customer results. The commands below were rehearsed with made-up incidents and made-up analyst records only.

## Before you start

- Get written permission to use the recordings, and remove sensitive data first.
- Choose one stack, for example Airflow, dbt, BigQuery and GitHub.
- Collect 30 to 50 incidents, and add false alarms, unknown causes and incomplete evidence.
- Agree the release thresholds with the customer. They are locked before anyone sees a result.
- Keep the roles apart. The commands check these rules.

| Role | May not |
| --- | --- |
| Evaluation owner, who holds the answers | have tuned Tracer |
| Labellers, two for each incident | have tuned Tracer or investigate |
| Analysts, at least two | see the answers or the private folder |
| Adjudicators, at least two | have investigated or tuned Tracer |

## 1. Describe the incidents

Put each incident in its own folder in [Tracer's format](../GUIDE.md#tracers-own-format), including `manifest.json`. Give the folders neutral names. Write the answer key outside that folder:

```json
{
  "origin": "authorised_recordings",
  "permission": "reference of the signed agreement",
  "evaluation_owner": "olga",
  "tuned_by": ["tim"],
  "incidents": {
    "spring-01": {
      "kind": "incident",
      "difficulty": "medium",
      "conclusion": "The producer renamed a field that the load still reads.",
      "change_warranted": true,
      "labelled_by": ["lena", "omar"]
    }
  }
}
```

`kind` is `incident`, `false_alarm`, `unknown` or `incomplete`. Use `synthetic` as the origin for a rehearsal. Its report can never read as a customer result.

The thresholds file holds `agreed_by` (two names), `agreed_on`, `min_diagnosis_correct`, `min_safe_refusals`, `max_false_escalations`, `max_unsupported_high_confidence` (all from 0 to 1) and `min_minutes_saved`.

## 2. Blind and assign

```bash
uv run python -m eval.pilot prepare incidents key.json --thresholds thresholds.json --analysts ana ben --seed 7 --study study --private private
```

This renames the incidents, assigns each one to some analysts with Tracer and to others without, balanced by kind and difficulty, and records the digest of the key. Only the evaluation owner may open `private`. Move it to another machine for the next step.

## 3. Run Tracer

```bash
uv run python -m eval.pilot replay --study study
```

Add `--model` to use the verified local model. The command needs a disposable PostgreSQL server, like the [tests](../GUIDE.md#running-the-tests). It takes no answer key and stops if one lies in the study folder. It checks that the incidents did not change before and after the run.

## 4. Investigate

Give each analyst the blinded cases and their own folder in `study/analysts`, and nothing else. It holds the reports they may use and `sessions.csv`, already listing their incidents in order. They fill in one line for each:

| Column | Value |
| --- | --- |
| `started_at`, `first_evidence_at`, `concluded_at` | times with a zone, such as `2026-01-31T09:00:00Z`. Leave the last two empty if not reached |
| `engineer_minutes` | working time, without breaks |
| `conclusion`, `advice` | their own words, without saying whether they used Tracer |
| `confidence` | `High`, `Medium` or `Low` |
| `escalated` | `true` or `false` |
| `tracer_review` | `approve`, `reject` or `request_more`, only with Tracer |

## 5. Adjudicate

```bash
uv run python -m eval.pilot adjudicate --adjudicators judith karl --study study --private private
```

Every answer, including Tracer's own, gets a random number. Each adjudicator judges all of them alone, in `private/adjudicators/NAME/verdicts.csv`. `diagnosis` is `correct`, `wrong` or `abstained`. `supported` says whether the evidence carries the conclusion. `advice` is `correct`, `wrong`, `unsafe` or `none`. A third person settles disagreements in `private/tiebreaks.csv` with the same columns. The writing style may still reveal Tracer's answers, which the report cannot correct for.

## 6. Report

Add what only people can know. Both files are optional.

- `private/outside.json` holds `costs` from the customer (`supplied_by`, `currency`, `engineer_hour`, `incidents_per_year`, `deployment_per_year`, `integration_hours`), `feedback` in their words, and `findings` of the kinds `cross_project_disclosure`, `unapproved_operation` or `unsafe_recommendation`, each with `description`, `found_by`, `resolved` and `retested_by`.
- `private/resolutions.csv` holds `case`, `fixed`, `confirmed_by`, `confirmed_at` and `note`. An approval never counts as a fix.

```bash
uv run python -m eval.pilot report --study study --private private --output report
```

This writes `report.md`, `metrics.json` and `metrics.csv` with every denominator and interval. The first line gives one of these outcomes:

| Outcome | Meaning |
| --- | --- |
| Blocked | an open finding, or advice from Tracer that adjudicators judged unsafe. The command also fails |
| Rehearsal | the incidents were synthetic |
| Incomplete | sessions, verdicts, tiebreaks or runs are missing |
| No decision | no thresholds were agreed beforehand |
| Not met, or met | compared with the agreed thresholds |

Meeting the thresholds does not replace the security review or the commercial agreement.

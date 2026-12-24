# Output format

Every investigation produces one approval package. `package.json` is the complete, machine-readable record; `report.html` and the review screen show the same content to a person, and both are made from the JSON. The schema is [schemas/approval_package.schema.json](../schemas/approval_package.schema.json), and `make validate` checks exports against it.

| File | Contents |
|---|---|
| `package.json` | the package described below |
| `report.html` | the same content as one page, with no outside links |
| `trace.ndjson` | the investigation trace, one event per line |
| `usage.json` | time, tokens, model calls, tool calls, processor time and memory of the run. `model_gpu_memory_mb` is what the model server reports; Ollama 0.40 gives a value on a machine without a GPU too |

## Where to find each required item

| Required item | Field in `package.json` |
|---|---|
| **Level 1** | |
| Incident identification and summary | `identity`, `observation.trigger`, `observation.verdict` and `verdict_reason` |
| Initial signal | `observation.alerts` |
| Classification and severity | `diagnosis.failure_class`, `observation.severity` (`level`, `rule`, and `factors` with the evidence for each) |
| Affected components | `observation.locations`, `investigation.impact` |
| Investigation activities | `trace.ndjson`, `investigation.loops`, `run_declaration.source_calls` |
| Evidence and references | `evidence.records` (source, location, time, digest, sanitised values), `evidence.derivations` (calculations and their inputs) |
| Timeline | `investigation.timeline` |
| Evaluated hypotheses | `investigation.hypotheses` (`status`, `evidence_for`, `evidence_against`, `closure_reason`) |
| Upstream and downstream dependencies | `investigation.dependencies` (`upstream`, `downstream`, and `propagation` in order) |
| Root cause and causal relationships | `diagnosis.root_cause_statement`, `claims`, `causal_links` |
| Confidence | `diagnosis.cause_grade`, `grade_reasons`, `leading_standing` |
| Missing evidence and limitations | `diagnosis.missing_checks`, `open_questions`, `investigation.coverage_gaps`, `knowledge` |
| **Level 2 adds** | |
| Remediation action | `recommendation.response_type`, `description` |
| Repository, file, configuration or component | `recommendation.target`, `proposed_change` (`repository`, `file`, `line`, `setting`, `resource`) |
| Proposed change | `recommendation.proposed_change.diff`, labelled `PROPOSED, NOT APPLIED` |
| Justification | `recommendation.evidence_ids`, `recommendation.proposed_change.basis` |
| Risks and impact | `recommendation.risks`, `prerequisites`, and `affected_components` with the record that shows each one |
| Validation | `recommendation.validation` |
| When to stop | `recommendation.stop_conditions`, each one an event that the reviewer can observe |
| Rollback | `recommendation.rollback` |
| Approval package | the whole file, with `review` for the decision |

At Level 1 the `recommendation` section says that no change is proposed at this level.

A follow-up run is a new revision with its own copy of the evidence. `identity.follow_up_question` holds the question, `follow_up_answer` what the records say to it, and `what_changed` what differs from the reviewed revision: the conclusions as `[before, after]`, `evidence_added`, `evidence_changed`, `evidence_removed`, `evidence_not_read_again`, and the gaps and questions that were `_closed` or `_opened`. The earlier revision and its decision never change.

## Known, inferred, assumed, missing

`knowledge` separates what the package rests on:

| Field | Meaning |
|---|---|
| `confirmed` | statements that a record shows directly, with evidence IDs |
| `inferred` | statements that follow from several records |
| `assumed` | what had to be taken as true, such as a time zone that a file does not state |
| `evidence_available` | how many records of each kind were read |
| `evidence_unavailable` | records that were asked for and could not be read |

## Values

| Field | Values |
|---|---|
| `observation.verdict` | `REAL`, `RECOVERED`, `FALSE_ALARM`, `INCONCLUSIVE` |
| `observation.severity.level` | `S1` to `S4`; `None` for a false alarm; `Unassessed` when nothing shows whether the signal is real. `provisional: true` means that a business impact is not recorded |
| `diagnosis.cause_grade` | `High`, `Medium`, `Low`. Rules set it; a model can only lower it |
| `diagnosis.failure_class` | the class of the leading mechanism. `other` when the failure is real and no known mechanism has an observation of its own; `root_cause_statement` then says that no cause is established and quotes the error, and `missing_checks` names what would tell the candidates apart |
| `diagnosis.narrative[].source`, `wording` | who chose the line (`rules` or `model`) and whose words it is in: `claims` (the validated claims' own sentences) or `model` |
| `diagnosis.leading_standing` | `established`, `supported`, `suspected`, `weak`, `none` |
| `investigation.hypotheses[].status` | `supported`, `weakened`, `rejected`, `unresolved` |
| `recommendation.status` | `proposed_not_applied`, `withheld_pending_evidence`, `none` |
| `review.decision_state` | `awaiting_review`, `approved`, `rejected`, `more_requested`. An approval is a record; nothing is executed |
| `identity.reasoning` | `rules_only` or `model` |

Evidence IDs start with `E`, calculations with `D`, claims with `C` and hypotheses with `H`. Every ID used in the package is defined in the same package.

## Trace events

Each line of `trace.ndjson` has `seq`, `ts`, `stage` and `type`:

| `type` | Says |
|---|---|
| `stage_started`, `stage_completed` | the step, and which step comes next |
| `check_selected`, `read_completed` | the question, the tool, the source, why it was chosen, the outcome and the evidence IDs |
| `hypothesis_opened`, `hypothesis_updated` | a possible cause, and each change of its status with the reason |
| `suspicious_text` | text in a record that tried to give instructions; it was set aside and is quoted nowhere else |
| `loop_return`, `budget_limit` | a return to an earlier step, or why the investigation stopped |
| `read_denied`, `degraded` | a read outside the permitted scope, and a part that could not be used |
| `model_call`, `claim_rejected`, `claim_removed` | a request to the model, and a claim that the checks did not accept |
| `conclusion` | the cause, confidence, reasons, limits and open questions |
| `package_published` | the revision and its fingerprint |

## Example

[docs/example](example) holds one complete export.

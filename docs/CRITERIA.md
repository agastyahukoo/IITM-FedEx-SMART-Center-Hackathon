# Where to check each judging criterion

Open an incident in the review interface to inspect the following criteria.

## Level 1

| Criterion | What Tracer does | Check it |
|---|---|---|
| Problem understanding | separates the late dashboard from the step that failed first | slides 2 and 3 |
| Technical architecture | one gateway reads, one worker reasons, a person decides | [DESIGN.md](DESIGN.md), section 1 |
| Incident detection | a scheduled check notices failures with no alert sent, and stays silent on a repaired glitch | `make lab`, then `break` and `break glitch` |
| Autonomous investigation | ranks the reads that are left, picks one, updates every explanation, stops by itself | **Steps** tab, or `trace.ndjson` |
| Root cause analysis | 49 mechanisms, each supported or rejected by observations | **Hypotheses** tab; [EVALUATION_REPORT.md](EVALUATION_REPORT.md), section 2 |
| Evidence grounding | every claim opens its record; a separate checker re-reads the packages | any evidence number; `make validate` |
| Cross-component correlation | joins records by run, batch, revision, identity and lineage, never by time alone | **Impact** tab, "How the failure travelled" |
| Incident impact assessment | affected and at-risk consumers, and a severity from six recorded factors | **Impact** tab; [OUTPUT_FORMAT.md](OUTPUT_FORMAT.md) |
| Generalisability | seven suites frozen before their first run; first scores published | [EVALUATION_REPORT.md](EVALUATION_REPORT.md), section 1; [ADDING_A_CLASS.md](ADDING_A_CLASS.md) |
| Robustness and reliability | finishes a sound package on damaged evidence and without the model | `make robust` |
| Uncertainty management | says "no cause is established", withholds the change and lists the next reads | `make local BUNDLE=eval/cases/unfamiliar_mechanism` |
| Innovation | mechanisms made of observations; import by meaning; a model that may doubt but never raise a grade | [ATTRIBUTION.md](ATTRIBUTION.md), first table |
| Security and responsible AI | read-only roles, masking, instructions in evidence set aside | `make local BUNDLE=eval/cases/a5_injection`; [ACCESS.md](ACCESS.md) |
| Computational efficiency | seconds with rules, minutes with a 4B model on a CPU; usage recorded for every run | **Run** tab, `usage.json`; the usage declaration |
| Practical applicability | reads the exports a team already has | `make local BUNDLE=/path/to/folder` |
| Reproducibility | the same evidence gives the same package | `tests/test_reproducible.py`; `./verify-tracer.sh` |

## Level 2

| Criterion | What Tracer does | Check it |
|---|---|---|
| Correctness of the remediation | the change is built from the recorded earlier state or the proven rename | **Proposal** tab |
| Technical feasibility | names the file, line or setting, as a diff where code changes | **Proposal** tab |
| Appropriateness and minimality | one small change; none when the grade is Low | compare `golden_documented` (one line changed), `golden` (withheld, because its contract does not prove that the fields mean the same) and `unfamiliar_mechanism` in `eval/cases` |
| Risk and impact | risks and who is affected, listed with the change | **Proposal** tab |
| Validation and rollback | checks to run before and after, and how to go back | **Proposal** tab |
| Completeness of the approval package | JSON with a published schema, and the same content as a page | `make validate`; [schema](../schemas/approval_package.schema.json) |
| Effectiveness of the approval mechanism | approve, reject with a reason, or ask for more; the decision names the exact revision and applies nothing | decision bar on any incident |

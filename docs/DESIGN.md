# Tracer: technical design

Tracer takes one abnormal signal from a data platform and works out whether it is real, what failed first, why, and what should change. It hands a person one package to approve, reject or send back. It cannot act on the systems it reads.

## 1. Architecture

![Services and what each may reach](architecture.svg)

Each service has its own database role and network. Only the gateway can read a source, and no service can write to one. State, budgets and trace are saved in one transaction after each stage, so a crashed worker resumes from the last finished stage.

**Signals.** An investigation starts from a signed webhook alert, a problem in plain words, a ticket, a folder of evidence, or Tracer's own scheduled check of a project's records. The check looks for failed runs, late deliveries, unusual measurements and failing calls, and groups those that one cause explains.

## 2. Agentic workflow and orchestration

LangGraph runs five stages. The agent decides which records to read next, when to go back and when to stop.

1. **Observe.** The alert is tested against its own rule: lateness against the delivery policy, run history, table metrics, or a service's errors and quota. The result is real, recovered, false alarm or inconclusive. The lineage is walked upstream to the first component that failed or never started.
2. **Investigate.** The failing run is compared with the last healthy one. Symptoms select playbooks, and each mechanism becomes a hypothesis. Permitted reads are ranked by how well they separate the open hypotheses, up to four in a round.
3. **Diagnose.** Claims are built from the leading hypothesis and checked. If the grade is below High and a useful read remains, the run returns to step 2, at most twice, and records why.
4. **Recommend** (Level 2). When the records hold the earlier state, the advice carries one small change, labelled "PROPOSED, NOT APPLIED", with the components it touches, risks, prerequisites, checks, stop conditions and a rollback. Otherwise the change is withheld and the missing evidence is named.
5. **Prepare.** The package is checked against its schema, scanned again for secrets, fingerprinted and stored as a fixed revision.

| The agent decides | From |
|---|---|
| whether the signal is real | the alert's own rule, tested on the records |
| which explanations to open and close | the observations each one needs, and those that rule it out |
| which record to read next | how many open explanations the answer would separate |
| whether to go back or stop | the grade, the reads left, and the time and token budget |
| whether to propose a change or withhold it | the grade, and whether the earlier state is on record |

A person decides everything after that.

**Example.** A dashboard is 15 minutes late. Two steps upstream, `zephyr_stage_orders` failed on `net_cents`. Two schema captures show that the field became `net_amount_minor`; the unchanged query still reads the old name; the batch carries the revision that the producer released four minutes before. Both contract versions give the two fields the same type, unit, scale and null policy, so Tracer proposes one changed line of SQL. It set aside a defect in the query, because the same code succeeded half an hour earlier.

## 3. Framework and playbooks

There is one playbook for each of the nine failure classes, with 49 mechanisms in all. A mechanism lists the observations that must hold, those that rule it out, and the reads that would settle it. Each of the 70 observations is a small function that answers yes, no or unknown and cites its records.

```yaml
- id: field_changed_at_source_reader_unchanged
  expected_observations:
    - schema_field_removed
    - failure_references_removed_field
    - reader_unchanged_between_runs
    - reader_expects_removed_field
    - producer_change_before_failure
  contradicting_observations: [failure_references_name_present_in_input]
  confirming_checks: [{capability: warehouse.schema.get, role: input_table}]
```

**Unknown failures.** A generic playbook is always active. It compares the failing run with the last healthy one, quotes the error, says what the records rule out and asks for the next reads. It never proposes a change.

**Adding a failure class** takes a playbook, not a change to the agent: copy `playbooks/_template.yaml`, describe the mechanisms with registered observations (or add a function for a new one), name the confirming reads and the allowed responses, then run `make validate-playbooks` and add a test incident. `tests/test_temporary_playbook.py` adds a class this way. Details: `docs/ADDING_A_CLASS.md`.

## 4. Data sources and tool integrations

The agent's tools are 19 read capabilities. Each names one kind of record and accepts an opaque handle, a time window and a limit.

| Source | Capabilities |
|---|---|
| Orchestrator (Airflow, Composer) | runs and attempts, deployments, repository file at a known revision |
| Warehouse (BigQuery, others) | jobs, schemas, load and quality profile, lineage |
| Services and cloud | logs, metrics, service health, quotas |
| Governance | catalogue, delivery policy, data contracts, alerts, past incidents |

Exports in other shapes are recognised by what their columns mean and converted. A new source needs a mapping in `config/source_mappings`, not code in the agent.

**Model.** Qwen3 8B, or 4B without a GPU, runs locally in Ollama. We chose a small open-weights model because the rules carry the reasoning that must be exact. It returns JSON to a fixed schema, runs on an ordinary laptop, costs nothing per call, and keeps records on the machine. Its version is pinned by digest. It fills four roles, and each answer is checked before use:

| Role | May | May not |
|---|---|---|
| Planner | order permitted reads, suggest two more mechanisms | read outside the catalogue |
| Diagnostician | add cited claims, lower a grade for a recorded doubt | raise a grade |
| Adviser | add risks and checks | extend or loosen the action |
| Narrator | choose which validated claims the summary tells | change what they say |

If the model is off, slow or wrong, the rules finish the package, which records each role's status.

## 5. Evidence retrieval, correlation and confidence

Every record keeps its source, position, time, digest and masked fields under an evidence ID. Records are joined by run, batch, revision, identity and lineage; closeness in time alone never links two events. A change counts as a cause only when its resource, identity, operation, direction and time all fit the failure, and a release only when a record ties it to the failing batch. The rest are listed as set aside, with the reason.

Every claim passes six checks: its citations exist and contain what it quotes; the record belongs to that run; cause comes before effect; a mechanism links them; impact is shown, not only reachable; and the strongest rival is rejected or listed as open.

| Grade | Rule |
|---|---|
| High | every link is established, two independent sources agree, nothing contradicts, no rival has a record behind it |
| Medium | the mechanism is supported, but a link or a rival is open |
| Low | only symptoms, or one second-hand message; no change is proposed |

**Severity** follows from six recorded factors: criticality, affected dependencies, business impact, data availability, agreed deadline, and duration. A severity without a recorded business impact is marked provisional.

## 6. Security controls and guardrails

- **Read-only.** There is no SQL, URL, path or command parameter. Scope, window and budget are checked before any read, and refusals are logged. `docs/ACCESS.md` lists the rights of each part and the matching cloud roles.
- **Human gate.** Every run ends at "awaiting review". A decision names the exact revision. No "applied" state exists.
- **Untrusted data.** Text that reads like an instruction is taken out of the record, flagged in the trace and shown as a warning.
- **Sensitive data.** Credentials and personal data are masked in the gateway, before storage and before the model.
- **Budget.** 15 minutes, six model calls and 28,000 tokens for each run. Time, tokens, tool calls, processor time and memory are reported.
- **Reproducible.** Model digest, prompt hashes, seed and settings are in every package. A test compares two whole packages.
- **No hard-coding.** A test searches the product code for every name used in the test data. Renaming every asset gives the same diagnosis.

## 7. Assumptions and limitations

**Assumptions.** Recorded times are correct within a stated margin; a time without a zone is UTC. Lineage marked verified is right. The last successful run is a fair picture of normal. Each assumption used is listed in the package.

**Limitations**

- Sources are exported records. There is no live connection to a cloud project yet; the gateway's adapter interface is where one would go.
- A cause outside the 49 mechanisms gets Low and a list of next reads, not an explanation.
- Checks on model text compare words, so only rule-built claims carry the causal chain.
- When two unrelated failures overlap, the earliest leads and the other is listed.
- All test incidents are synthetic. First-run results on unseen ones are in `docs/EVALUATION_REPORT.md`.

# How Tracer works

Tracer takes one warning sign from a data platform and works out whether it is real, what failed first, why, and what should change. A person then approves, rejects or sends back the result. Tracer cannot act on the systems it reads.

## 1. The parts

![Services and what each may reach](architecture.svg)

- **Gateway:** the only part that can read your data. It masks secrets and personal details before anything is stored.
- **Worker:** does the investigating. It sees only what the gateway gives it.
- **API and review page:** where a person reads the report and decides.
- **Database:** each part has its own restricted login. Progress is saved after every stage, so a crashed run can resume.

An investigation can start from an alert, a problem described in plain words, a folder of evidence, or Tracer's own scheduled check.

## 2. The five stages

LangGraph runs these stages in order:

1. **Observe.** Is the warning real? Tracer checks it against the records, then walks upstream to the first step that failed.
2. **Investigate.** It compares the failed run with the last good one, lists possible causes, and reads whatever best separates them.
3. **Diagnose.** It builds the explanation and checks every claim. If it is still unsure and more reading could help, it goes back to stage 2, at most twice.
4. **Recommend.** It proposes one small change with its risks, checks and rollback. If the evidence is too thin, it proposes no change and says what is missing. Level 1 skips this stage.
5. **Prepare.** It checks the report, scans it again for secrets and saves it as a fixed version.

**Example.** A dashboard is 15 minutes late. Two steps upstream, a job failed on the field `net_cents`. The records show that a release renamed the field to `net_amount_minor` four minutes earlier, while the query still used the old name. Both versions of the data contract say the two fields mean the same thing, so Tracer proposes a one-line change to the query.

## 3. How it finds a cause

Each of the nine failure types has a playbook, with 49 mechanisms in all. A mechanism is one specific way to fail. It lists what must be seen, what would rule it out and what to read next. Each of the 70 observations is a small function that answers yes, no or unknown, and points to its evidence.

- If nothing matches, Tracer says that no cause is established, quotes the error and lists what to check next.
- Two events being close in time is never enough to call one the cause.
- The code contains no names from the test data, and a test checks this.

| Confidence | Meaning |
|---|---|
| High | every link is proven, two independent sources agree, and no other cause has evidence behind it |
| Medium | the cause is supported, but one link or another possible cause is still open |
| Low | only symptoms are known, so no change is proposed |

## 4. Tools and the AI model

The agent has 19 read capabilities, such as runs, logs, schemas, metrics, deployments and quotas. None of them accepts a query, a web address or a command.

The optional model is Qwen3, running locally in Ollama. We chose it because it is open, free to run and keeps the data on the machine. The rules do the exact reasoning, and every model answer is checked:

| Role | It may | It may not |
|---|---|---|
| Planner | choose which permitted record to read first | read anything else |
| Diagnostician | add claims with evidence, or lower the confidence | raise the confidence |
| Adviser | add risks and checks | change the proposed action |
| Narrator | choose which checked claims to tell | change the facts |

If the model is off, slow or wrong, the rules finish the report.

## 5. Safety

- **Read-only.** Source folders are mounted read-only, and Tracer has no way to apply a change.
- **A person decides.** Approval is tied to one exact version of the report. A proposal with withheld text cannot be approved.
- **Private data is masked.** This covers passwords, tokens, names, emails, phone numbers, card numbers, Aadhaar and PAN.
- **Text in the evidence is never obeyed.** Text that looks like an instruction to the agent is set aside and flagged.
- **Limits.** Each run gets 15 minutes, six model calls and 28,000 tokens. Usage is recorded in every report.

For a real Google Cloud project, use a service account with viewer roles only: BigQuery metadata and resource viewer, logging, monitoring, asset, quota and service health viewer. Do not give it `bigquery.dataViewer`, `editor` or `owner`.

## 6. Results

We built both the test cases and the agent, and ran these tests with the model turned off. "First run" is the score before we fixed what the suite found. The later score shows only that those fixes work.

| Test suite | First run | After fixes |
|---|---:|---:|
| 1. Incidents in Tracer's own format | 14 of 32 | 32 of 32 |
| 2. Raw evidence folders | 17 of 20 | 20 of 20 |
| 3. Exports from common tools | 2 of 12 | 12 of 12 |
| 4. Reports, spreadsheets and notes | 4 of 12 | 12 of 12 |
| 5. Nested events and status pages | 4 of 12 | 12 of 12 |
| 6. More tool exports | 5 of 12 | 12 of 12 (one answer key corrected) |
| 7. More tool exports, other failures | 7 of 12 | 12 of 12 (one answer key widened) |

We also broke the parcel system 35 times and ran three healthy checks, without telling Tracer:

| Measure | First run | After fixes, new seeds |
|---|---:|---:|
| Noticed, or rightly stayed silent | **38 of 38** | 38 of 38 |
| One incident for one break | **34 of 35** | 35 of 35 |
| First failing component | **32 of 35** | 35 of 35 |
| Failure class (34 scored later) | **24 of 35** | 34 of 34 |
| Cause | **23 of 35** | 35 of 35 |
| No wrong cause stated as supported | **35 of 35** | 35 of 35 |

The parcel results are saved in [eval/lab_results](../eval/lab_results).

## 7. Limits

- Tracer reads exported files. It has not been run against a live cloud project.
- A cause outside its playbooks gets a Low grade and a list of next steps, not an explanation.
- It can miss a cause such as a sudden jump in input volume, or a related change that no record links to the failure.
- If two unrelated things break at once, it explains the first and lists the other.
- A 12-digit Aadhaar number without spaces is masked only when a word such as "Aadhaar" comes before it.
- Times without a time zone are read as UTC.
- All test incidents are made up.

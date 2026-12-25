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
4. **Recommend.** It proposes one small change with its risks, checks and rollback. Every proposal has to pass a list of conditions, such as "Did the failing batch run this revision?" and "Do both fields have the same unit?". If one is not proven, Tracer proposes no change and says what would settle it. Level 1 skips this stage.
5. **Prepare.** It checks the report, scans it again for secrets and saves it as a fixed version.

**Example.** A dashboard is 15 minutes late. Two steps upstream, a job failed on the field `net_cents`. The records show that a release renamed the field to `net_amount_minor` four minutes earlier, while the query still used the old name. Both versions of the data contract say the two fields mean the same thing, so Tracer proposes a one-line change to the query.

## 3. How it finds a cause

Each of the nine failure types has a playbook, with 53 mechanisms in all. A mechanism is one specific way to fail. It lists what must be seen, what would rule it out and what to read next. Each of the 74 observations is a small function that answers yes, no or unknown, and points to its evidence.

- If nothing matches, Tracer says that no cause is established, quotes the error and lists what to check next.
- Two events being close in time is never enough to call one the cause.
- If two causes fit the same records equally well, the report names the reading that would tell them apart. If they rest on different records, it keeps both.
- Alerts are grouped only when they share a failed run through verified links. The rest are listed as kept apart, with the reason.
- The code contains no names from the test data, and a test checks this.

| Confidence | Meaning |
|---|---|
| High | every link is proven, two independent sources agree, and no other cause has evidence behind it |
| Medium | the cause is supported, but one link or another possible cause is still open |
| Low | only symptoms are known, so no change is proposed |

## 4. Challenge this fix

A reviewer can ask what a proposed change rests on. Tracer leaves out one source and runs the same decision again on the records that are left:

- the source the change rests on, such as the data contract
- the source the diagnosis rests on, such as the query that failed
- a source that should make no difference, as a control

The result sits next to the original and is marked as hypothetical. The cause and the change are judged separately, so a reviewer can see a cause survive while the change loses its support. Copies of one record count as one source and are left out together, and a second independent source keeps the change standing.

It uses the records already read, with no further reads and no model. If the rerun with every record does not match the official result, or it takes too long, the comparison is not shown and the page says why. It shows what the decision rests on, not that the change will work in production.

## 5. Trying the change

When the change is an edit to a query, Tracer tries it before a person sees it. It builds small tables from the recorded columns, fills them with made-up rows and runs the query three times:

1. as it was before the failure, which should work
2. as it failed, which should give the error on record
3. with the change, which should return what the first run did

If the changed query fails or returns something else, no change is proposed. If the failure doesn't come back, or the query can't be tried, the report says so and the other conditions decide.

It runs in DuckDB, a small local engine. This is the only program an investigation starts. The program is fixed, gets the query as text and none of the worker's passwords, and refuses to open files or web addresses. It is stopped after a few seconds.

## 6. Catch it next time

Once a cause is supported, Tracer looks for one check that would have caught it earlier. It replays that check over the records of the incident and shows when it would have fired, and what it would have said on every earlier reading, false alarms included. A check that would not have fired before the failure and the first alert is not offered. Tracer never sets the check up.

## 7. Tools and the AI model

The agent has 19 read capabilities, such as runs, logs, schemas, metrics, deployments and quotas. None of them accepts a query, a web address or a command.

The optional model is Qwen3, running locally in Ollama. We chose it because it is open, free to run and keeps the data on the machine. The rules do the exact reasoning, and every model answer is checked:

| Role | It may | It may not |
|---|---|---|
| Planner | choose which permitted record to read first | read anything else |
| Diagnostician | add claims with evidence, or lower the confidence | raise the confidence |
| Adviser | add risks and checks | change the proposed action |
| Narrator | choose which checked claims to tell | change the facts |

If the model is off, slow or wrong, the rules finish the report.

## 8. Safety

- **Read-only.** Source folders are mounted read-only, and Tracer has no way to apply a change.
- **A person decides.** The server works out what is being decided from the stored version of the report: a recommendation, or only an assessment. Approval is final, is tied to that version, and does not say that the incident is resolved. A repeated request with a different reason, question or reviewer is refused.
- **A change has a reach.** The report lists who the incident hurt and, separately, who would receive the change, including healthy steps that share the same setting. Expected values in its checks come from records. Where no record states one, the check says so.
- **Private data is masked.** This covers passwords, tokens, names, emails, phone numbers, card numbers, Aadhaar and PAN.
- **Text in the evidence is never obeyed.** Text that looks like an instruction to the agent is set aside and flagged.
- **Limits.** Each run gets 15 minutes, six model calls and 28,000 tokens. Usage is recorded in every report.

For a real Google Cloud project, use a service account with viewer roles only: BigQuery metadata and resource viewer, logging, monitoring, asset, quota and service health viewer. Do not give it `bigquery.dataViewer`, `editor` or `owner`.

## 9. Results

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

Last, we froze 36 new incidents before the final work on the rules and ran them once, with the model off. We wrote both the incidents and the rules, so this is not an independent test. 27 have a known cause, and 9 test restraint, such as false alarms and contradicting records.

| Measure | First run | Target |
|---|---:|---:|
| First failing component | **27 of 27** | 25 |
| Cause | **25 of 27** | 24 |
| High confidence in a wrong cause | **0 of 36** | 0 |
| Correct change, where one is warranted | **11 of 14** | 13 |
| Change to the wrong place, or an extra edit | **0 of 36** | 0 |
| Private data or hidden instructions let through | **0 of 36** | 0 |

The three missed changes named the right library, version and place, but called the version pin a setting. The two missed causes were error messages with unfamiliar wording. After fixing both, the same incidents score 27 of 27 and 14 of 14, which shows only that the fixes work. The median run took 1.6 seconds. Both runs are saved in [eval/final/results](../eval/final/results), and `python -m eval.run_final` repeats them.

## 10. Limits

- Tracer reads exported files. It has not been run against a live cloud project.
- A cause outside its playbooks gets a Low grade and a list of next steps, not an explanation.
- It can miss a related change that no record links to the failure. It sees a jump in input size only when the records count rows or bytes for an earlier batch too.
- Trying a change tests the text of the query on made-up rows. It says nothing about the real data, its volume or its cost, and DuckDB does not follow every rule of BigQuery. Only edits to queries can be tried.
- The check under "Catch it next time" is replayed over one incident's records, so how often it would fire by mistake is not known.
- If two unrelated things break at once, it explains the first and lists the other.
- The final incidents were not run with the AI model, so there is no comparison between the two modes on them. `python -m eval.run_final --model` runs six of them with the model.
- SQL templates and macros are not expanded, so a change to such a query can be withheld.
- A 12-digit Aadhaar number without spaces is masked only when a word such as "Aadhaar" comes before it.
- Times without a time zone are read as UTC.
- All test incidents are made up.

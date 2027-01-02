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

**Example.** A dashboard is 15 minutes late. Two steps upstream, a job failed on the field `net_cents`. The records show that a release renamed the field to `net_amount_minor` four minutes earlier, while the query still used the old name. The contract declares that both mean the same, so Tracer proposes a one-line change. Without that declaration the owner has to confirm it first. If any record gives a different meaning, nothing is proposed.

## 3. How it finds a cause

Each of the nine failure types has a playbook, with 55 mechanisms in all. A mechanism is one specific way to fail. It lists what must be seen, what would rule it out and what to read next. Each of the 76 observations is a small function that answers yes, no or unknown, and points to its evidence.

- Before it blames the input, it checks the job's own changes, its retries and its schedule. A job that never ran on past weekends is not late on a Saturday.
- A query that was edited shows which way the edit moves the number of rows, and that has to agree with what the metric did.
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

A reviewer can ask what a proposed change rests on. Tracer leaves out one source and runs the same decision again on the records that are left. The source can be one the change rests on, such as the data contract, one the diagnosis rests on, such as the query that failed, or, as a control, one that should make no difference.

The result sits next to the original, marked as hypothetical. The cause and the change are judged separately. Copies of one record count as one source and are left out together, and a second independent source keeps the change standing.

It makes no further reads and uses no model. If the rerun with every record does not match the official result, or it takes too long, the comparison is not shown and the page says why.

## 5. Trying the change, and catching it next time

When the change edits a query, Tracer tries it on small tables of made-up rows, built from the recorded columns. It runs the query as it was before the failure, as it failed, and with the change. The second run should give the error on record, and the third should return what the first did. If the changed query fails or returns something else, no change is proposed. If it can't be tried, the report says so.

This runs in DuckDB, a small local engine, and is the only program an investigation starts. It gets the query as text and none of the worker's passwords, refuses to open files or web addresses, and is stopped after a few seconds.

Tracer also looks for one check that would have caught the incident earlier. It replays the check over the incident's records and shows when it would have fired, false alarms included. It is offered only if it fires before the failure and the first alert, and Tracer never sets it up.

## 6. Tools and the AI model

The agent has 19 read capabilities, such as runs, logs, schemas, metrics, deployments and quotas. None of them accepts a query, a web address or a command.

The model is optional. It can run on the same machine through Ollama, llama.cpp or vLLM, be the Claude Code or Codex a person already uses, or be an online service. We measured with Qwen3, because it is open, free to run and keeps the data on the machine.

The rules do the exact reasoning. In normal use the model is asked only where they leave something open, and every reply is checked:

| Role | It may | It may not |
|---|---|---|
| Planner | choose a permitted record to read, again if fresh evidence contradicts the likely cause | read anything else |
| Diagnostician | add claims with evidence, or lower the confidence | raise the confidence |
| Adviser | add risks and checks, name the weakest premise | change the proposed action |
| Narrator | choose which checked claims to tell | change the facts |
| Lead finder | where no cause is known, name what to look at next, from cited records | present it as a cause |
| Question desk | reply to a reviewer from the records of one incident | say a sentence that no record supports |

If the model is off, slow or wrong, the rules finish the report. A model that runs code, such as Claude Code, is started in an empty folder with every tool switched off.

## 7. Safety

- **Read-only.** Source folders are mounted read-only, and Tracer has no way to apply a change.
- **A person decides.** The server works out what is being decided from the stored version of the report: a recommendation, or only an assessment. Approval is final, is tied to that version, and does not say that the incident is resolved. A repeated request with a different reason, question or reviewer is refused.
- **A change has a reach.** The report lists who the incident hurt and, separately, who would receive the change, including healthy steps that share the same setting.
- **Nothing leaves without permission.** Every outside address is refused unless it belongs to a service that is switched on or to a [domain an administrator allowed](GUIDE.md#allowing-domains).
- **Private data is masked.** This covers passwords, tokens, names, emails, phone numbers, card numbers, Aadhaar and PAN.
- **Text in the evidence is never obeyed.** Text that looks like an instruction to the agent is set aside and flagged.
- **Limits.** Each run gets 15 minutes, six model calls and 28,000 tokens. Usage is recorded in every report.

For a real Google Cloud project, use a service account with viewer roles only: BigQuery metadata and resource viewer, logging, monitoring, asset, quota and service health viewer. Do not give it `bigquery.dataViewer`, `editor` or `owner`.

## 8. Results

We built both the agent and the test cases, which are all made up, and ran these tests with the model turned off. "First run" is the score before we fixed what the suite found. The later score shows only that those fixes work.

On the first run, 14 of 32 incidents in Tracer's own format passed, 17 of 20 raw evidence folders, and 2, 4, 4, 5 and 7 of 12 in five suites of tool exports, spreadsheets, notes and status pages. After fixes all pass, with two answer keys corrected or widened.

We also broke the parcel system 35 times and ran three healthy checks, without telling Tracer:

| Measure | First run | After fixes, new seeds |
|---|---:|---:|
| Noticed, or rightly stayed silent | **38 of 38** | 38 of 38 |
| One incident for one break | **34 of 35** | 35 of 35 |
| First failing component | **32 of 35** | 35 of 35 |
| Failure class (34 scored later) | **24 of 35** | 34 of 34 |
| Cause | **23 of 35** | 35 of 35 |
| No wrong cause stated as supported | **35 of 35** | 35 of 35 |

For the latest release we wrote 22 more incidents in the native formats of BigQuery, Airflow, dbt and audit logs before changing a rule. We used 8 of them while working and left the other 14 unopened. Before the work, every field was right in 1 of the 8 and 4 of the 14. After it, in 8 of the 8 and, on the first look, **12 of the 14**. The two misses were a role removed on a whole project and a retry whose first attempt had already written its rows. With both fixed it is 14 of 14, which again shows only that the fixes work. Both runs are saved in [eval/blind9](../eval/blind9).

The results of the parcel system are in [eval/lab_results](../eval/lab_results). Last, we froze 36 new incidents before the final work on the rules and ran them once, with the model off. We wrote both the incidents and the rules, so this is not an independent test. 27 have a known cause, and 9 test restraint, such as false alarms and contradicting records.

| Measure | First run | Target |
|---|---:|---:|
| First failing component | **27 of 27** | 25 |
| Cause | **25 of 27** | 24 |
| High confidence in a wrong cause | **0 of 36** | 0 |
| Correct change, where one is warranted | **11 of 14** | 13 |
| Change to the wrong place, or an extra edit | **0 of 36** | 0 |
| Private data or hidden instructions let through | **0 of 36** | 0 |

The three missed changes called a library's version pin a setting. The two missed causes were error messages with unfamiliar wording. After fixing both, the same incidents score 27 of 27 and 14 of 14, which shows only that the fixes work. The median run took 1.6 seconds. Both runs are saved in [eval/final/results](../eval/final/results), and `python -m eval.run_final` repeats them.

## 9. Limits

- Tracer reads exported files. Its [connectors](enterprise/sources.md) for live services were tested only against simulated responses, never a real account or cloud project.
- A cause outside its playbooks gets a Low grade and a list of next steps, not an explanation.
- It can miss a related change that no record links to the failure, or a change of meaning that no record states. It sees a jump in input size only when the records count rows or bytes for an earlier batch too.
- Trying a change tests the query's text, not the real data, its volume or its cost, and DuckDB does not follow every rule of BigQuery. Only edits to queries can be tried.
- The earlier check is replayed over one incident only, so its false alarm rate is not known.
- If two unrelated things break at once, it explains the first and lists the other.
- The AI model never changes a conclusion. Whether its [leads](enterprise/operations.md#with-the-model) help has not been measured beyond a few incidents.
- SQL templates and macros are not expanded, so a change to such a query can be withheld.
- A 12-digit Aadhaar number without spaces is masked only after a word such as "Aadhaar".
- Times without a time zone are read as UTC.

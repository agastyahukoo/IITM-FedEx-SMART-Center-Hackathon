"""What an engineer should see before and after acting, with the value or range that the records support.

Every expected value is copied from a record. Where no record states one, the check says so and names who can.
"""

import re

from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import AcceptanceCheck, ChangeKind, Recommendation, ResponseType
from tracer.worker.analysis.facts import FactContext, manifest_for_batch
from tracer.worker.analysis.runs import attempts_for, batch_of

MOST, BASELINE = 9, 3
STOP_AND_ASK = "Stop, and ask the owner of {} before anything else is changed."
KEEP_OUTPUT = "Keep the last verified output marked stale and do not release the batch."
JOINS = re.compile(r"\b(?:join|unnest|union)\b", re.I)
GROUPS = re.compile(r"\b(?:group\s+by|select\s+distinct)\b", re.I)


def check(
    stage: str, question: str, expected: str | None, if_not: str, records: list[str], ask: str = ""
) -> AcceptanceCheck:
    return AcceptanceCheck(
        stage="before" if stage == "before" else "after",
        question=question,
        expected=expected or f"No record that was read states it{f'; {ask} has to' if ask else ''}.",
        known=expected is not None,
        if_not=if_not,
        evidence_ids=list(dict.fromkeys(records))[:4] if expected else [],
    )


def starting_state(fc: FactContext, rec: Recommendation) -> list[AcceptanceCheck]:
    change = rec.proposed_change
    if change is None:
        return []
    records = [fc.book.items[i] for i in change.evidence_ids if i in fc.book.items]
    ids = [r.evidence_id for r in records]
    if change.kind is ChangeKind.code_patch:
        run = fc.failing_run()
        used = [run.evidence_id] if run is not None and run.revision == change.revision else []
        return [
            check(
                "before",
                f"Which revision of {change.file} is deployed now?",
                f"{change.revision}, the revision of the failing run" if used else change.revision,
                "Stop: the lines may differ, so the edit has to be worked out again from the deployed file.",
                [*used, *ids],
                rec.owner or "its owner",
            )
        ]
    made = next((r for r in records if r.source_type == "deployment_event"), None)
    if made is None:
        return []
    values = made.values
    if change.kind is ChangeKind.access_binding:
        return [
            check(
                "before",
                f"Does {values.get('identity')} still lack {values.get('permission')} on {values.get('resource')}, and was the removal unintended?",
                "still removed; the owner confirms that nobody meant to remove it",
                "Escalate to the owner: an intended removal is not to be undone, and no wider role replaces it.",
                ids,
            ),
            check(
                "after",
                f"Which operation can {values.get('identity')} do again?",
                f"{fc.reading().permission or 'the denied operation'} on {values.get('resource')}, and nothing that the removed binding did not allow",
                f"Remove the binding again and escalate to {rec.owner or 'the owner of the resource'}.",
                [*ids, *fc.cite("permission")[0]],
            ),
        ]
    now, before = values.get("new_value"), values.get("previous_value")
    found = [
        check(
            "before",
            f"What is {change.setting or 'the revision'} on {change.resource} now?",
            str(now if now is not None else values.get("revision") or "") or None,
            "Stop: someone changed it since, so this advice starts from a state that no longer exists.",
            ids,
            rec.owner or "its owner",
        )
    ]
    healthy = fc.healthy_run()
    if healthy and healthy.event_time and made.event_time and healthy.event_time < made.event_time:
        prior = before if before is not None else values.get("previous_revision")
        found.append(
            check(
                "after",
                f"What is {change.setting or 'the revision'} on {change.resource} after the change?",
                f"{prior}, the value in effect when run {healthy.values.get('run_id')} succeeded"
                if prior is not None
                else None,
                "Return to the present value and escalate; no other value is supported by a healthy run.",
                [*ids, healthy.evidence_id],
                rec.owner or "its owner",
            )
        )
    return found


def partial_output(fc: FactContext, component: str) -> AcceptanceCheck:
    tried = attempts_for(fc.book, component, fc.target_batch())
    failed = [a for a in tried if a.state == "failed"]
    many = f" after {len(failed)} failed attempts" if len(failed) > 1 else ""
    return check(
        "before",
        f"Does the output of {component} already hold rows of the affected batch{many}?",
        "no rows" if failed else None,
        "Do not rerun. Have the owner remove or complete the partial output first.",
        [i for a in failed for i in a.ids],
        f"the owner of {component}",
    )


def delivery(fc: FactContext) -> list[AcceptanceCheck]:
    manifest = manifest_for_batch(fc)
    if manifest is None:
        return []
    v, ids = manifest.values, [manifest.evidence_id]
    found = []
    if v.get("partitions_expected") and v.get("partitions_arrived") != v["partitions_expected"]:
        found.append(
            check(
                "before",
                f"How many partitions of {v.get('asset')} have arrived?",
                f"{v['partitions_expected']} of {v['partitions_expected']}; {v.get('partitions_arrived', 'an unknown number')} had arrived when the manifest was sealed",
                "Keep waiting or escalate to the sender. Do not run on a partial input.",
                ids,
            )
        )
    if v.get("duplicate_keys"):
        found.append(
            check(
                "after",
                f"How many keys of {v.get('asset')} are repeated in the batch?",
                f"0; the manifest reports {v['duplicate_keys']} now",
                KEEP_OUTPUT,
                ids,
            )
        )
    return found


def contract(fc: FactContext, rec: Recommendation) -> list[AcceptanceCheck]:
    change = rec.proposed_change
    if change is None or change.kind is not ChangeKind.code_patch:
        return []
    found = []
    named = {w.lower() for w in re.findall(r"\w+", change.diff)}
    records = [r for r in fc.book.of_type("data_contract") if r.values.get("asset") == fc.input_name()]
    for record in records[-1:]:
        for one in record.values.get("fields") or []:
            name = str(one.get("name") or "")
            if name.lower() not in named:
                continue
            kept = [str(one[k]) for k in ("type", "unit") if one.get(k)]
            if one.get("nullable") is False:
                kept.append("no nulls")
            if kept:
                found.append(
                    check(
                        "after",
                        f"What does {name} hold in the affected batch?",
                        f"{', '.join(kept)}, as contract {record.values.get('contract_id') or record.values.get('version')} says",
                        f"Take the edit back: the values do not mean what the reader needs. {KEEP_OUTPUT}",
                        [record.evidence_id],
                    )
                )
    code = fc.reader_code()
    text = " ".join(str(t) for t in code.values.get("lines", {}).values()) if code else ""
    if code is not None and GROUPS.search(text):
        found.append(
            check(
                "after",
                "Do the grouped totals match the source batch?",
                "the same total per group; the row count is smaller than the source, because the query groups rows",
                f"Do not compare plain row counts here. {KEEP_OUTPUT}",
                [code.evidence_id],
            )
        )
    elif code is not None:
        found.append(
            check(
                "after",
                "Do rows, keys and totals of the output match the source batch?",
                "the rows per source row that the query gave before the edit, because it joins other inputs, and no new repeated key"
                if JOINS.search(text)
                else "one output row for each source row that passes the query's own filters, and no repeated key",
                KEEP_OUTPUT,
                [code.evidence_id],
            )
        )
    return found


def usual_range(fc: FactContext, component: str) -> list[AcceptanceCheck]:
    """The range earlier batches had. It describes the past and is not a limit that anyone set."""
    assets = {component, fc.input_name()} | {
        str(e["to"]) for e in fc.state.edges if e["from"] == component and e["verification"] == "verified"
    }
    target = fc.target_batch()
    series: dict[tuple[str, str, str], list[Evidence]] = {}
    for sample in fc.book.of_type("metric_sample"):
        v, batch = sample.values, batch_of(sample)
        early = batch is not None and target is not None and batch < target
        if v.get("asset") in assets and early and isinstance(v.get("value"), int | float):
            key = (str(v["asset"]), str(v.get("metric")), str(v.get("column") or ""))
            series.setdefault(key, []).append(sample)
    found = []
    for (asset, metric, column), samples in sorted(series.items()):
        if len(samples) < BASELINE:
            continue
        values = [s.values["value"] for s in samples]
        what = f"{metric.replace('_', ' ')}{f' of {column}' if column else ''}"
        found.append(
            check(
                "after",
                f"What is the {what} of {asset} for the affected batch?",
                f"{min(values):g} to {max(values):g}, the range of the {len(values)} earlier batches that were read",
                "Outside that range, ask the owner whether the difference is real before the batch is released.",
                [s.evidence_id for s in samples[-4:]],
            )
        )
    return found[:2]


def outside_condition(fc: FactContext, rec: Recommendation, component: str) -> list[AcceptanceCheck]:
    found = []
    full = [q for q in fc.book.of_type("quota_usage") if q.values.get("limit")]
    for q in full[-1:]:
        found.append(
            check(
                "before",
                f"How much of {q.values.get('metric')} of {q.values.get('service')} is used?",
                f"below the limit of {q.values['limit']}; it was {q.values.get('usage')} when sampled",
                "Wait for the quota to reset, or escalate if it does not reset before the next batch is due.",
                [q.evidence_id],
            )
        )
    for i in fc.other("provider_incident_overlaps_failure").evidence_ids[:1]:
        if (event := fc.book.items.get(i)) and event.source_type == "provider_incident":
            over = event.values.get("ended_at")
            found.append(
                check(
                    "before",
                    f"Has the incident at {event.values.get('service')} ended?",
                    f"ended at {over}, as the provider reports"
                    if over
                    else "reported as ended by the provider; it was open when read",
                    "Keep waiting. Escalate to the provider when the next batch is due and it is still open.",
                    [i],
                )
            )
    if rec.response_type in {ResponseType.wait_and_recheck, ResponseType.escalation} and not found:
        seen = [r for r in fc.book.of_type("service_log") if str(r.values.get("severity")).upper() == "ERROR"]
        if seen:
            v = seen[-1].values
            status = f"status {v['status']}" if v.get("status") else "an error"
            found.append(
                check(
                    "before",
                    f"Does {v.get('service') or 'the service'} answer {component} without {status}?",
                    f"yes; it answered with {status} until {v.get('last_time')}",
                    "Do not rerun yet. Escalate to the owner of the service when the next batch is due.",
                    [seen[-1].evidence_id],
                )
            )
    return found


def acceptance(fc: FactContext, rec: Recommendation, component: str) -> list[AcceptanceCheck]:
    found = [
        *starting_state(fc, rec),
        *outside_condition(fc, rec, component),
        partial_output(fc, component),
        *delivery(fc),
        *contract(fc, rec),
        check(
            "after",
            f"How does {component} end for the affected batch?",
            "it succeeds, with one published output for the batch",
            rec.rollback,
            [],
        ),
        *usual_range(fc, component),
    ]
    return sorted(found[:MOST], key=lambda c: c.stage != "before")

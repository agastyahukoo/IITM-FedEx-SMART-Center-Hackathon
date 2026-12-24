from tracer.worker.analysis.calls import exact
from tracer.worker.analysis.facts import FactContext, FactResult, fact

SYMPTOM_FACTS: dict[str, tuple[str, str]] = {
    "credential_rejected_error": (
        "credential",
        "The failure reports an expired, revoked or invalid credential.",
    ),
    "certificate_rejected_error": ("certificate", "The failure reports a certificate that was not accepted."),
    "quota_limit_error": ("quota", "The failure reports an exhausted quota."),
    "location_mismatch_error": ("location", "The failure reports resources in different locations."),
    "time_limit_error": ("time_limit", "The failure reports that the work ran past its time limit."),
    "lock_conflict_error": ("lock", "The failure reports a lock conflict with other work."),
    "worker_lost_error": (
        "worker_lost",
        "The failure reports that the worker running the task stopped or lost contact.",
    ),
    "missing_object_error": (
        "missing_object",
        "The failure names a table, file or object that was not found.",
    ),
    "value_rejected_error": ("value", "The failure reports a value that does not have the expected format."),
    "type_mismatch_error": ("type", "The failure reports an operation on an unexpected data type."),
    "schema_rejected_error": (
        "shape",
        "The failure reports that the columns of what arrived are not those of the table it is written to.",
    ),
    "null_violation_error": ("null", "The failure reports a null in a field that must have a value."),
    "duplicate_key_error": (
        "duplicate",
        "The failure reports duplicate rows for a key that must be unique.",
    ),
    "query_rejected_error": ("query", "The failure reports an error in the query itself."),
    "statement_malformed_error": (
        "malformed",
        "The failure reports a statement that cannot be parsed, which no change in the data can cause.",
    ),
    "throttling_error": ("throttled", "The failure reports that a dependency throttled its requests."),
    "dependency_unavailable_error": (
        "unavailable unanswered",
        "The failure reports that a dependency was unavailable or did not reply.",
    ),
    "program_error": (
        "program",
        "The failure is an error of the program itself, such as a missing attribute or a null reference.",
    ),
}


def register(fact_id: str, symptoms: str, description: str) -> None:
    @fact(fact_id, description)
    def compute(fc: FactContext) -> FactResult:
        if not fc.error_text():
            return FactResult(None, note="the failing run recorded no error text")
        reading = fc.reading()
        symptom = next((s for s in symptoms.split() if s in reading.symptoms), symptoms.split()[0])
        ids, provenance = fc.cite_symptom(symptom)
        seen = symptom in reading.symptoms
        note = reading.evidence.get(symptom, "") if seen else "the error text reports something else"
        return FactResult(seen, ids, note, provenance)


for name, (sign, text) in SYMPTOM_FACTS.items():
    register(name, sign, text)


CONSUMERS = {"dashboard", "extract"}


@fact(
    "delivery_unanswered_error",
    "The step that delivers the result to its consumer reports that its request got no reply.",
)
def delivery_unanswered_error(fc: FactContext) -> FactResult:
    if not fc.error_text():
        return FactResult(None, note="the failing run recorded no error text")
    if "unanswered" not in fc.reading().symptoms:
        return FactResult(False, note="the error text reports something else")
    name = fc.state.locations.get("first_failing_component")
    served = [
        e["to"]
        for e in fc.state.edges
        if e["from"] == name
        and e["verification"] == "verified"
        and (h := fc.book.handle_by_name(e["to"])) is not None
        and h.resource_type in CONSUMERS
    ]
    if not served:
        return FactResult(False, note=f"no verified consumer is served by {name}")
    ids, provenance = fc.cite_symptom("unanswered")
    return FactResult(True, ids, fc.reading().evidence["unanswered"], provenance | {"consumer": served[0]})


REFUSED = range(400, 500)
OTHER_CAUSES = {401, 403, 407, 408, 425, 429}


@fact(
    "dependency_rejected_request",
    "The dependency answered and refused the request, so repeating it cannot succeed.",
    (("logs.query", "producer"),),
)
def dependency_rejected_request(fc: FactContext) -> FactResult:
    calls = fc.calls()
    refused = [c for c in calls.errors if c.status in REFUSED and c.status not in OTHER_CAUSES]
    reported = "rejected_request" in fc.reading().symptoms
    ids, _ = fc.cite_symptom("rejected_request") if reported else ([], {})
    if refused:
        last = refused[-1]
        values = fc.book.items[last.evidence_id].values
        examples = values.get("examples") or [values.get("message") or values.get("template")]
        message = str(examples[-1] or "").strip()
        return FactResult(
            True,
            sorted({*(c.evidence_id for c in refused), *ids}, key=lambda i: int(i[1:])),
            f"status {last.status}",
            {"service": last.service, "status": last.status, "message": message, "calls": exact(refused)},
            f"{last.service} refused the request with status {last.status}: “{message}”."
            if message and last.service
            else "",
        )
    if reported:
        return FactResult(True, ids, fc.reading().evidence["rejected_request"])
    if not calls.before and not fc.error_text():
        return FactResult(None, note="no service call of the batch and no error text")
    seen = sorted({c.evidence_id for c in calls.before}, key=lambda i: int(i[1:]))
    return FactResult(False, seen or ids, "no refused request is recorded")

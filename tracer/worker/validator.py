import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import networkx as nx

from tracer.domain.base import Verdict
from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import Claim, ClaimStatus, Hypothesis, HypothesisStatus
from tracer.worker.analysis.attribution import unconfirmed
from tracer.worker.analysis.consumption import confirms
from tracer.worker.analysis.facts import FactResult
from tracer.worker.analysis.runs import attempts_for, batch_of, confirmed_elsewhere, disputing, job_link
from tracer.worker.book import EvidenceBook
from tracer.worker.restate import recorded

CAUSAL = {"caused", "initiated"}
ORDERED = CAUSAL | {"preceded"}
IMPACT_SOURCES = {"freshness_sample", "task_run", "consumer_schedule"}
PASS, FAIL, NA = "pass", "fail", "n/a"


def normalise(text: str) -> str:
    return " ".join(text.split()).lower()


@dataclass
class ValidationContext:
    book: EvidenceBook
    facts: dict[str, FactResult]
    hypotheses: list[Hypothesis]
    graph: "nx.DiGraph[str]"
    root: str | None
    open_questions: list[str] = field(default_factory=list)
    verdict: Verdict | None = None
    impact_since: datetime | None = None
    leading_id: str | None = None
    excluded_jobs: frozenset[str] = frozenset()


def record_text(book: EvidenceBook, ident: str) -> str | None:
    evidence = book.items.get(ident)
    if evidence is not None:
        return normalise(
            f"{evidence.excerpt or ''} {json.dumps(evidence.values, sort_keys=True, default=str)}"
        )
    derivation = book.derivations.get(ident)
    if derivation is not None:
        return normalise(
            json.dumps({"p": derivation.parameters, "r": derivation.result}, sort_keys=True, default=str)
        )
    return None


def source_text(book: EvidenceBook, ident: str) -> str | None:
    evidence = book.items.get(ident)
    if evidence is not None:
        return f"{evidence.excerpt or ''} {json.dumps(evidence.values, default=str)}"
    derivation = book.derivations.get(ident)
    if derivation is not None:
        return f"{derivation.kind} {derivation.method} {json.dumps([derivation.parameters, derivation.result], default=str)}"
    return None


def check_citations(claim: Claim, vc: ValidationContext) -> str:
    cited = [*claim.supporting_ids, *claim.conflicting_ids]
    if not claim.supporting_ids:
        return f"{FAIL}: no supporting record cited"
    excluded = sorted(vc.excluded_jobs.intersection(claim.supporting_ids))
    if excluded and (claim.on_chain or claim.relation in CAUSAL | {"failed"}):
        return f"{FAIL}: {', '.join(excluded)} could not be linked to the investigated execution"
    missing = [i for i in cited if i not in vc.book.items and i not in vc.book.derivations]
    if missing:
        return f"{FAIL}: unknown or cross-incident ids {missing}"
    for ident in claim.supporting_ids:
        evidence = vc.book.items.get(ident)
        if evidence is not None and not evidence.locator:
            return f"{FAIL}: {ident} has no source locator"
    if not set(claim.supporting_ids) - set(claim.conflicting_ids):
        return f"{FAIL}: every supporting record is also cited against the claim; counterevidence cannot support it"
    for ident in claim.supporting_ids:
        if problem := derivation_problem(vc.book, ident):
            return f"{FAIL}: {problem}"
    backing = [i for i in claim.supporting_ids if i not in claim.conflicting_ids]
    texts = [t for i in backing if (t := record_text(vc.book, i)) is not None]
    haystack = " ".join(texts)
    for snippet in claim.quoted:
        if normalise(snippet) not in haystack:
            return f"{FAIL}: a quoted text is in none of the records cited for the claim"
    for value in claim.values:
        if normalise(str(value)) not in haystack:
            return f"{FAIL}: value {value!r} not found in cited records"
    return PASS


def derivation_problem(book: EvidenceBook, ident: str, path: tuple[str, ...] = ()) -> str | None:
    derivation = book.derivations.get(ident)
    if derivation is None:
        return None
    if ident in path:
        return f"derivation {path[0]} is circular"
    for source in derivation.inputs:
        if source not in book.items and source not in book.derivations:
            return f"derivation {ident} rests on {source}, which was not retrieved in this run"
        if problem := derivation_problem(book, source, (*path, ident)):
            return problem
    return None


def disputed(claim: Claim, record: Evidence, book: EvidenceBook) -> str | None:
    tried = attempts_for(book, record.values.get("task"), batch_of(record), backfill=True)
    against = disputing(tried, record)
    if not against:
        return None
    if confirmed_elsewhere(book, tried) is None:
        return (
            f"{FAIL}: the records of this run disagree on how it ended ({', '.join(against)} says otherwise)"
        )
    if not set(against) <= set(claim.conflicting_ids):
        return f"{FAIL}: {', '.join(against)} contradicts this run record and is not cited against the claim"
    return None


def typed_support(claim: Claim, vc: ValidationContext) -> str:
    if claim.mechanism_fact:
        result = vc.facts.get(claim.mechanism_fact)
        if result is None or result.holds is not True:
            return f"{FAIL}: the predicate {claim.mechanism_fact} does not hold"
        if not set(result.evidence_ids) & set(claim.supporting_ids):
            return f"{FAIL}: no cited record carries the predicate {claim.mechanism_fact}"
        return PASS
    if claim.relation == "failed":
        for ident in claim.supporting_ids:
            evidence = vc.book.items.get(ident)
            if evidence is None or evidence.source_type not in {"task_run", "warehouse_job"}:
                continue
            name = evidence.values.get("task") or vc.book.name_of(evidence)
            status = str(evidence.values.get("status") or evidence.values.get("state") or "").lower()
            batch = str(evidence.values.get("batch") or "")
            if evidence.source_type == "warehouse_job":
                if status == "failed" and any(
                    run.values.get("task") == claim.subject
                    and str(run.values.get("batch") or "") in claim.object
                    and job_link(run, evidence).status == "compatible"
                    for run in vc.book.of_type("task_run")
                ):
                    return PASS
            elif name == claim.subject and status == "failed" and batch in claim.object:
                return disputed(claim, evidence, vc.book) or PASS
        return f"{FAIL}: no cited run of {claim.subject} failed for the stated batch"
    if claim.relation in CAUSAL:
        return f"{FAIL}: no predicate binds this causal claim to the cited records"
    return NA


def check_grounding(claim: Claim, vc: ValidationContext) -> str:
    typed = typed_support(claim, vc)
    if typed.startswith(FAIL) or claim.origin != "model":
        return typed

    statement, problem = recorded(claim, vc.book)
    return PASS if statement else f"{FAIL}: {problem}"


def check_relevance(claim: Claim, vc: ValidationContext) -> str:
    for ident in claim.supporting_ids:
        evidence = vc.book.items.get(ident)
        if evidence is None:
            continue
        if evidence.resource_handle and evidence.resource_handle not in vc.book.handles:
            return f"{FAIL}: {ident} concerns a resource outside this case"
        if evidence.source_type == "repo_file" and (
            claim.revision is None or evidence.revision != claim.revision
        ):
            return f"{FAIL}: {ident} is revision {evidence.revision}, the claim concerns {claim.revision}; a current file cannot prove what ran earlier"
    return PASS


def uncertainty(claim: Claim, book: EvidenceBook) -> timedelta:
    values = [
        e.clock_uncertainty_ms or 0 for i in claim.supporting_ids if (e := book.items.get(i)) is not None
    ]
    return timedelta(milliseconds=max(values, default=0))


def check_temporal(claim: Claim, vc: ValidationContext) -> str:
    if claim.relation not in ORDERED:
        return NA
    if claim.effect_time is None or (claim.cause_time is None and claim.relation != "caused"):
        return f"{FAIL}: trigger or failure time missing"
    if claim.cause_time is None:
        return f"{NA}: no record says when the cause arose, so the order is not claimed"
    if claim.cause_time > claim.effect_time + uncertainty(claim, vc.book):
        return f"{FAIL}: the alleged trigger ({claim.cause_time.isoformat()}) is after the failure ({claim.effect_time.isoformat()})"
    return PASS


def check_mechanism(claim: Claim, vc: ValidationContext) -> str:
    if claim.relation not in CAUSAL:
        return NA
    if not claim.mechanism_fact:
        return f"{FAIL}: timing only establishes association, no mechanism check connects trigger to failure"
    result = vc.facts.get(claim.mechanism_fact)
    if result is None or result.holds is not True:
        return f"{FAIL}: mechanism check {claim.mechanism_fact} is not established"
    uncited = [i for i in result.evidence_ids if i not in claim.supporting_ids]
    if uncited:
        return f"{FAIL}: mechanism evidence {uncited} is not cited by the claim"
    return PASS


def check_attribution(claim: Claim, vc: ValidationContext) -> str:
    if claim.relation not in CAUSAL:
        return NA
    result = vc.facts.get(claim.mechanism_fact or "")
    linked = set(result.evidence_ids) if result is not None else set()
    changes = [
        i for i in claim.supporting_ids if (e := vc.book.items.get(i)) and e.source_type == "deployment_event"
    ]
    if stray := [i for i in changes if i not in linked]:
        return f"{FAIL}: no record links the change {', '.join(stray)} to this failure"
    if changes and (why := unconfirmed(vc.facts, claim.mechanism_fact)):
        return f"{FAIL}: {why}"
    return PASS if changes else NA


def check_propagation(claim: Claim, vc: ValidationContext) -> str:
    if claim.relation not in {"affected", "at_risk"}:
        return NA
    subject = claim.subject
    if not (
        vc.root
        and subject
        and subject in vc.graph
        and vc.root in vc.graph
        and nx.has_path(vc.graph, vc.root, subject)
    ):
        return f"{FAIL}: no verified path from {vc.root} to {subject}"
    impact = [
        i
        for i in claim.supporting_ids
        if (e := vc.book.items.get(i)) is not None
        and e.source_type in IMPACT_SOURCES
        and (e.source_type != "consumer_schedule" or confirms(e.values, vc.impact_since))
    ] + [
        i
        for i in claim.supporting_ids
        if i in vc.book.derivations and vc.book.derivations[i].kind == "lateness"
    ]
    if claim.relation == "affected" and not impact:
        return f"{FAIL}: reachability alone is not confirmed impact; no run, freshness or consumption evidence for the affected batch"
    return PASS


def strongest_rival(hypotheses: list[Hypothesis]) -> Hypothesis | None:
    others = [
        h
        for h in hypotheses
        if h.source != "generic"
        and (h.status is not HypothesisStatus.supported or h.relation == "independent")
    ]
    if not others:
        return None
    return max(
        others,
        key=lambda h: (
            h.relation in {"competes", "independent"},
            h.status is not HypothesisStatus.rejected and h.defining_observed,
            h.status is not HypothesisStatus.rejected and bool(h.evidence_for),
            len(h.evidence_for),
            h.status is not HypothesisStatus.rejected,
            len(h.evidence_for) - len(h.evidence_against),
            h.hypothesis_id,
        ),
    )


def check_alternatives(claim: Claim, vc: ValidationContext) -> str:
    if claim.relation not in CAUSAL:
        return NA
    rival = strongest_rival([h for h in vc.hypotheses if h.hypothesis_id != vc.leading_id])
    if rival is None:
        return f"{FAIL}: no alternative explanation was tested"
    if rival.status is HypothesisStatus.rejected and rival.evidence_against:
        return PASS
    if any(rival.hypothesis_id in q for q in vc.open_questions):
        return PASS
    return f"{FAIL}: strongest rival {rival.hypothesis_id} is {rival.status.value} and not listed as open"


def validate_claim(claim: Claim, vc: ValidationContext) -> Claim:
    results = {
        "citation_integrity": check_citations(claim, vc),
        "grounding": check_grounding(claim, vc),
        "relevance": check_relevance(claim, vc),
        "temporal_order": check_temporal(claim, vc),
        "mechanism": check_mechanism(claim, vc),
        "attribution": check_attribution(claim, vc),
        "propagation": check_propagation(claim, vc),
        "alternatives": check_alternatives(claim, vc),
    }
    claim = claim.model_copy(update={"validator_results": results})
    fatal = ["citation_integrity", "grounding", "temporal_order"]
    if claim.origin == "model":
        fatal += ["relevance", "mechanism", "attribution", "propagation"]
    if any(results[name].startswith(FAIL) for name in fatal):
        return claim.model_copy(update={"status": ClaimStatus.rejected})
    if all(not r.startswith(FAIL) for r in results.values()):
        return claim.model_copy(update={"status": ClaimStatus.established})
    return claim.model_copy(update={"status": ClaimStatus.inferred})


def validate_claims(claims: list[Claim], vc: ValidationContext) -> tuple[list[Claim], list[Claim]]:
    checked = [validate_claim(c, vc) for c in claims]
    return [c for c in checked if c.status is not ClaimStatus.rejected], [
        c for c in checked if c.status is ClaimStatus.rejected
    ]


def independent_origins(ids: list[str], book: EvidenceBook) -> int:
    pending = list(ids)
    seen: set[str] = set()
    origins: set[str] = set()
    copies: set[tuple[str, str]] = set()
    while pending:
        ident = pending.pop()
        if ident in seen:
            continue
        seen.add(ident)
        if derived := book.derivations.get(ident):
            pending.extend(derived.inputs)
        elif evidence := book.items.get(ident):
            signature = (evidence.source_type, evidence.sha256)
            if evidence.sha256 and signature in copies:
                continue
            copies.add(signature)
            origins.add(origin_of(evidence))
    return len(origins)


def origin_of(evidence: Evidence) -> str:
    if evidence.source_type == "metric_sample":
        return f"metric:{evidence.values.get('asset')}:{evidence.values.get('metric')}"
    return evidence.origin_key

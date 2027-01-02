import json
import re
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import text

from tracer.common.canonical import canonical_hash
from tracer.common.logging import get_logger
from tracer.common.timeutil import parse_ts, utcnow
from tracer.domain.base import Grade, Severity, Verdict
from tracer.domain.cases import BudgetState
from tracer.domain.challenge import Challenge
from tracer.domain.evidence import Evidence
from tracer.domain.graph import Edge
from tracer.domain.package import (
    AiContribution,
    ApprovalPackage,
    CausalLink,
    Diagnosis,
    EvidenceSection,
    GroupedAlert,
    Identity,
    InputSource,
    Investigation,
    Locations,
    Observation,
    RunDeclaration,
    SeverityFactor,
    SeverityResult,
    Statement,
    Suggestion,
)
from tracer.domain.reasoning import (
    Claim,
    ClaimStatus,
    Hypothesis,
    ProposalDecision,
    RecommendationStatus,
)
from tracer.model.client import DisabledModelClient, ModelInfo, ModelUnavailable
from tracer.worker.analysis.eligibility import decide
from tracer.worker.analysis.revisions import follow_up_answer, follow_up_basis, what_changed
from tracer.worker.book import EvidenceBook, reads_of
from tracer.worker.challenge import challenge, unavailable
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.grounding import NAMED_CHANGE
from tracer.worker.leads import suggest_leads
from tracer.worker.narrative import narrate, rule_narrative, settled
from tracer.worker.privacy import fault, screen, withheld_in
from tracer.worker.relations import dependencies_of, knowledge_of, settled_severity
from tracer.worker.resources import machine, used
from tracer.worker.stages.investigate import fact_context
from tracer.worker.stages.recommend import deciding_case
from tracer.worker.stages.safeguards import withhold
from tracer.worker.state import WorkflowState
from tracer.worker.validator import derivation_problem

LEAST_LEFT_S = 15.0
HEADLINE = 160
log = get_logger("worker.prepare")
EXCLUDED_FROM_FINGERPRINT = {"review", "fingerprint"}


class PackageRejected(Exception):
    pass


def stamp(value: str | None) -> datetime | None:
    return parse_ts(value) if value else None


def links_from(state: WorkflowState) -> list[CausalLink]:
    chain = [c for c in state.claims if c.on_chain]
    return [
        CausalLink(
            order=n,
            claim_id=c.claim_id,
            statement=c.statement,
            status=c.status.value,
            supporting_ids=c.supporting_ids,
            counterevidence_ids=c.conflicting_ids,
            reversing_evidence=f"evidence that {c.object} did not hold would reverse this link",
        )
        for n, c in enumerate(chain, 1)
    ]


def root_statement(
    state: WorkflowState, leading: Hypothesis | None, mechanism: Claim | None, initiating: Claim | None
) -> str:
    if mechanism is None:
        if leading and state.cause.get("standing") == "suspected":
            return f"Suspected, not established: {state.cause.get('suspected') or leading.description}"
        parts = ["No cause is established."]
        component = state.locations.get("first_failing_component")
        if component and (quote := state.cause.get("reported")):
            parts.append(f"{component} reported: “{quote}”{'' if quote.endswith(('.', '…')) else '.'}")
        if excluded := state.cause.get("ruled_out"):
            parts.append(f"The records rule out: {', '.join(c.replace('_', ' ') for c in excluded)}.")
        return " ".join(parts)
    lead = mechanism.subject or mechanism.statement
    parts = [lead if mechanism.status is ClaimStatus.established else f"Inferred, not fully verified: {lead}"]
    if initiating is not None:
        parts.append(
            initiating.statement
            if initiating.status is ClaimStatus.established
            else f"Possible trigger, not fully verified: {initiating.statement}"
        )
    elif gap := state.cause.get("trigger_gap"):
        parts.append(str(gap))
    return " ".join(parts)


def diagnosis_of(state: WorkflowState) -> Diagnosis:
    chain = [c for c in state.claims if c.on_chain and c.status is not ClaimStatus.rejected]
    mechanism = next((c for c in chain if c.relation == "caused"), None)
    initiating = next((c for c in chain if c.relation == "initiated"), None)
    leading = next((h for h in state.hypotheses if h.hypothesis_id == state.cause.get("hypothesis_id")), None)
    rival = next((h for h in state.hypotheses if h.hypothesis_id == state.cause.get("rival")), None)
    return Diagnosis(
        symptom=chain[0].statement if chain else state.verdict_reason,
        initiating_event=initiating.statement if initiating else None,
        root_cause=mechanism.claim_id if mechanism else None,
        root_cause_statement=root_statement(state, leading, mechanism, initiating),
        failure_class=state.failure_class_final or state.failure_class_provisional or "unknown",
        causal_links=links_from(state),
        claims=state.claims,
        cause_grade=Grade(state.cause.get("grade", "Low")),
        grade_reasons=state.cause.get("reasons", []),
        counterevidence=[i for c in state.claims for i in c.conflicting_ids],
        missing_checks=state.cause.get("missing", []),
        open_questions=state.open_questions,
        rival=rival.model_dump(mode="json") if rival else None,
        leading_mechanism=leading.mechanism if leading else None,
        leading_standing=state.cause.get("standing", "none"),
    )


def alerts_of(state: WorkflowState, grouped: bool) -> list[GroupedAlert]:
    return [
        GroupedAlert(
            signal_id=a["signal_id"],
            source_event_id=a["source_event_id"],
            rule=a["rule"],
            fired_at=a["fired_at"],
            grouping_reason=a["grouping_reason"],
            evidence_ids=a.get("evidence_ids", []),
        )
        for a in state.alerts
        if a.get("grouped", True) is grouped
    ]


def observation_of(state: WorkflowState) -> Observation:
    severity = state.severity
    return Observation(
        trigger=f"alert on {state.alerting_asset}",
        trigger_evidence_ids=state.locations.get("trigger_evidence_ids", []),
        alerts=alerts_of(state, True),
        other_alerts=alerts_of(state, False),
        separate_issues=[Statement(**issue) for issue in state.separate_issues],
        verdict=state.verdict or Verdict.inconclusive,
        verdict_reason=state.verdict_reason,
        recovery_status=state.recovery_status,
        failure_class_provisional=state.failure_class_provisional,
        failure_class_final=state.failure_class_final,
        locations=Locations(
            alerting_asset=state.alerting_asset,
            first_failing_component=state.locations.get("first_failing_component"),
            first_failing_time=stamp(state.locations.get("first_failing_time")),
            suspected_initiating_change=next(
                (c.statement for c in state.claims if c.relation == "initiated"), None
            ),
            initiating_change_time=next(
                (c.cause_time for c in state.claims if c.relation == "initiated"), None
            ),
            ordering_note=state.locations.get("ordering_note"),
            evidence_ids=state.locations.get("trigger_evidence_ids", []),
        ),
        policy=state.policy,
        lateness=state.lateness,
        severity=SeverityResult(
            level=Severity(severity["level"]),
            rule=severity["rule"],
            provisional=severity.get("provisional", False),
            factors=[SeverityFactor(**f) for f in severity.get("factors", [])],
            elements=severity.get("elements", []),
            evidence_ids=sorted(
                {
                    key
                    for item in [*severity.get("elements", []), *severity.get("factors", [])]
                    for key in item.get("evidence_ids", [])
                }
            ),
            missing_policy_data=severity.get("missing", []),
            basis=severity.get("basis", {}),
        ),
    )


def edges_of(state: WorkflowState) -> list[Edge]:
    edges = []
    for e in state.edges:
        edges.append(
            Edge(
                from_handle=e["from"],
                to_handle=e["to"],
                kind=e["kind"],
                evidence_ids=e["evidence_ids"],
                verification="verified" if e["verification"] == "verified" else "candidate",
            )
        )
    return edges


ANSWERED = frozenset({"ok", "empty", "unsupported", "partial"})


def check_citations(package: ApprovalPackage) -> None:
    known = {r.evidence_id for r in package.evidence.records} | {
        d.derivation_id for d in package.evidence.derivations
    }
    cited = {i for c in package.diagnosis.claims for i in [*c.supporting_ids, *c.conflicting_ids]}
    cited.update(
        i
        for link in package.diagnosis.causal_links
        for i in [*link.supporting_ids, *link.counterevidence_ids]
    )
    claims = {c.claim_id for c in package.diagnosis.claims}
    cited.update(i for line in package.diagnosis.narrative for i in line.cites if i not in claims)
    linked = {link.claim_id for link in package.diagnosis.causal_links} | {package.diagnosis.root_cause}
    if unknown := linked - claims - {None}:
        raise PackageRejected(f"the causal chain names unknown claims {sorted(map(str, unknown))}")
    cited.update(package.recommendation.evidence_ids)
    if change := package.recommendation.proposed_change:
        if not change.evidence_ids:
            raise PackageRejected("the proposed change cites no record")
        cited.update(change.evidence_ids)
    if decision := package.recommendation.decision:
        cited.update(i for p in decision.premises for i in [*p.evidence_ids, *p.conflicting_ids])
    for scenario in package.challenge.scenarios if package.challenge else []:
        cited.update([*scenario.excluded.evidence_ids, *scenario.excluded.derivation_ids])
        cited.update(
            [*scenario.remaining_ids, *(i for p in scenario.changed_premises for i in p.evidence_ids)]
        )
        if set(scenario.remaining_ids) & set(scenario.excluded.evidence_ids):
            raise PackageRejected(f"scenario {scenario.scenario_id} rests on a record that it leaves out")
    cited.update(package.observation.trigger_evidence_ids)
    cited.update(package.observation.severity.evidence_ids)
    for section in (
        package.recommendation.affected_components,
        package.recommendation.exposure.assets if package.recommendation.exposure else [],
        package.recommendation.acceptance,
        package.investigation.impact,
        package.investigation.edges,
        package.investigation.timeline,
        package.observation.alerts,
        package.observation.severity.factors,
        package.investigation.dependencies.upstream,
        package.investigation.dependencies.downstream,
        package.investigation.dependencies.propagation,
        package.knowledge.confirmed,
        package.knowledge.inferred,
    ):
        for item in section:
            cited.update(item.evidence_ids)
    for hypothesis in package.investigation.hypotheses:
        cited.update(hypothesis.evidence_for + hypothesis.evidence_against)
    for derivation in package.evidence.derivations:
        cited.update(derivation.inputs)
    if cited - known:
        raise PackageRejected(f"claims cite unknown records {sorted(cited - known)}")
    book = EvidenceBook(
        items={r.evidence_id: r for r in package.evidence.records},
        derivations={d.derivation_id: d for d in package.evidence.derivations},
    )
    prose = package.recommendation.description
    refs = set(NAMED_CHANGE.findall(prose))
    if refs:
        cited_deployments = {
            str(record.values.get("deploy_id")).casefold()
            for ident in package.recommendation.evidence_ids
            if (record := book.items.get(ident)) is not None and record.source_type == "deployment_event"
        }
        missing = {ref.rstrip(".").casefold() for ref in refs} - cited_deployments
        if missing:
            raise PackageRejected(
                f"the recommendation names a change without its own source {sorted(missing)}"
            )
    for ident in book.derivations:
        if problem := derivation_problem(book, ident):
            raise PackageRejected(problem)


def readable_advice(package: ApprovalPackage) -> ApprovalPackage:
    rec = package.recommendation
    parts = [rec.proposed_change.model_dump() if rec.proposed_change else None, rec.before_after, rec.target]
    if rec.status is not RecommendationStatus.proposed_not_applied or not withheld_in(
        [*parts, rec.description, rec.rollback]
    ):
        return package
    reason = "part of the advice was withheld at the final privacy screen, so nobody could check it"
    decision = rec.decision or ProposalDecision(policy_version="none", playbook="none", outcome="withheld")
    component = package.observation.locations.first_failing_component or "the component"
    held = withhold(
        rec, component, decision.model_copy(update={"reasons": [reason], "scope": None, "premises": []})
    )
    return package.model_copy(update={"recommendation": held, "challenge": unavailable(reason)})


def fingerprint_of(package: dict[str, Any]) -> str:
    return canonical_hash({k: v for k, v in package.items() if k not in EXCLUDED_FROM_FINGERPRINT})


def token_counts(state: BudgetState) -> Literal["reported", "partly_estimated", "none"]:
    if state.model_calls_completed == 0:
        return "none"
    return "partly_estimated" if state.token_counts_estimated else "reported"


def followed(picked: dict[str, Any], state: WorkflowState, claims: list[Any]) -> Suggestion:
    ids = set(picked["evidence_ids"])
    cited = [c.claim_id for c in claims if ids & set(c.supporting_ids)]
    found = Suggestion(**picked)
    if cited and found.outcome == "returned":
        return found.model_copy(update={"outcome": "cited", "reason": f"cited in {', '.join(cited[:6])}"})
    if found.outcome == "returned":
        return found.model_copy(update={"reason": "it returned records that no published claim cites"})
    if found.outcome == "skipped" and not found.reason:
        why = state.stop_reason or "every open mechanism was settled first"
        return found.model_copy(update={"reason": f"not reached: {why}"})
    return found


def planner_results(state: WorkflowState, records: list[Evidence], claims: list[Any]) -> None:
    for role in state.ai_roles:
        if role.role == "planner" and role.status == "used" and (picked := state.model_check):
            ids = list(picked.get("evidence_ids", []))
            cited = [c.claim_id for c in claims if set(c.supporting_ids) & set(ids)]
            decision = role.decision
            decision.selected_check = picked["check"]
            decision.selected_evidence = ids[:20]
            decision.cited_by = cited
            decision.influence = "cited" if cited else "executed" if picked.get("executed") else "none"
            ran = (
                f"it ran first and returned {', '.join(ids[:6]) or 'no records'}"
                if picked.get("executed")
                else f"it was not run ({picked.get('outcome', 'not reached')})"
            )
            rank = picked.get("rule_rank")
            decision.effect = (
                f"selected {picked['check']} (rule rank {rank}); {ran}"
                + (
                    f"; the published diagnosis cites it in {', '.join(cited)}"
                    if cited
                    else "; the diagnosis does not cite it"
                )
                + (f". {decision.effect}" if decision.effect and decision.effect != "none" else "")
            )
        if role.role == "planner" and role.status == "used":
            for again in role.decision.attempts[1:]:
                told = again.verdict or again.fallback_reason or "; ".join(again.rejected)
                role.decision.effect += (
                    f". Asked again because {again.trigger}: "
                    + (f"it chose {again.model_choice}; " if again.model_choice else "")
                    + f"{told}; {again.consequence}"
                )
            role.decision.suggestions = [followed(s, state, claims) for s in state.model_checks]
            role.decision.result_ids = [
                e.evidence_id
                for e in records
                if any(
                    c.startswith(f"{e.capability} on ") and c.split(" on ", 1)[1] in e.origin_key
                    for c in role.decision.checks
                )
            ][:20]


def usage_of(ctx: RunContext, state: WorkflowState, declaration: RunDeclaration) -> dict[str, Any]:
    return {
        "run_id": state.run_id,
        "model_name": declaration.model_name,
        "model_digest": declaration.model_digest,
        "ollama_version": declaration.ollama_version,
        "input_tokens": declaration.tokens["input"],
        "generated_tokens": declaration.tokens["output"],
        "token_counts": declaration.token_counts,
        "model_calls": declaration.model_calls,
        "model_calls_completed": declaration.model_calls_completed,
        "model_calls_failed": declaration.model_calls_failed,
        "repairs": declaration.repairs,
        "source_calls": declaration.source_calls,
        "cache_hits": declaration.cache_hits,
        "retries": declaration.retries,
        "denials": declaration.denials,
        "elapsed_s": declaration.elapsed_s,
        "model_time_s": declaration.model_time_s,
        "resources": declaration.resources,
        "hardware_profile": machine(),
        "external_services": declaration.external_services,
        "cost_statement": declaration.cost_basis,
    }


def contribution_of(state: WorkflowState, enabled: bool, name: str, digest: str) -> AiContribution:
    for role in state.ai_roles:
        for attempt in role.decision.attempts:
            attempt.model_digest = digest if enabled else None
    used = [r.role for r in state.ai_roles if r.status == "used"]
    statement = (
        f"The model ({name}) {'helped as ' + ', '.join(used) if used else 'was consulted but none of its output was used'}. "
        "It can order permitted checks, choose one further check when new records contradict the explanation, propose open hypotheses, add claims that the validator checks, "
        "lower the grade, choose and order the claims of the summary, add risks and checks to the advice and name its weakest premise; it cannot read sources, "
        "raise a grade, change a recommendation's status without a record that the rules verify, or state a fact that no validated claim states."
        if enabled
        else AiContribution().statement
    )
    return AiContribution(model_enabled=enabled, model_name=name, statement=statement, roles=state.ai_roles)


def headline_of(cause: str) -> str:
    """The first sentence of the cause, short enough for one line of the queue."""
    first = re.split(r"(?<=[.!?])\s+(?=[A-Z])", cause.strip(), maxsplit=1)[0]
    return first if len(first) <= HEADLINE else first[: HEADLINE - 1].rstrip() + "…"


def conclusion_of(package: ApprovalPackage) -> dict[str, Any]:
    seen, found, severity = package.observation, package.diagnosis, package.observation.severity
    chain = [i for link in found.causal_links for i in link.supporting_ids]
    return {
        "outcome": seen.verdict.value,
        "question": "What does the investigation conclude, and how sure is it?",
        "evidence_ids": list(dict.fromkeys(chain or seen.trigger_evidence_ids)),
        "detail": {
            "first_failing_component": seen.locations.first_failing_component,
            "root_cause": found.root_cause_statement,
            "failure_class": found.failure_class,
            "confidence": found.cause_grade.value,
            "confidence_reasons": found.grade_reasons,
            "severity": severity.level.value,
            "severity_reason": severity.rule,
            "recommendation": package.recommendation.status.value,
            "missing_evidence": package.knowledge.evidence_unavailable,
            "open_questions": found.open_questions,
            "limits": [*package.identity.degraded_reasons, *package.run_declaration.coverage_gaps],
        },
    }


def challenged(ctx: RunContext, state: WorkflowState, deps: Deps) -> Challenge:
    budget = ctx.budget.state
    spent = budget.source_attempts_used, budget.model_calls_used
    try:
        if ctx.budget.remaining_s() < LEAST_LEFT_S:
            found = unavailable("the run had no time left for the comparison")
        else:
            settings = ctx.settings
            found = challenge(
                state, ctx.book, deps.registry, settings.patch.max_changed_lines, settings.anomaly.min_points
            )
    except Exception as error:
        log.error("challenge failed", run_id=state.run_id, **fault(error))
        found = unavailable("the comparison could not be completed")
    found.source_reads = budget.source_attempts_used - spent[0]
    found.model_calls = budget.model_calls_used - spent[1]
    ctx.trace.emit(
        "challenge_assessed",
        question="Which sources does the change depend on?",
        outcome=found.status,
        duration_ms=round(found.runtime_ms),
        evidence_ids=[i for s in found.scenarios for i in s.excluded.evidence_ids],
        detail={
            "reason": found.reason,
            "scenarios": [
                {
                    "id": s.scenario_id,
                    "excluded": s.excluded.evidence_ids,
                    "diagnosis": s.diagnosis,
                    "proposal": s.proposal,
                    "reason_codes": s.reason_codes,
                    "remaining": s.remaining_ids,
                }
                for s in found.scenarios
            ],
        },
    )
    return found


def coverage_notes(ctx: RunContext) -> list[str]:
    notes = [n for s in ctx.source_outcomes if s["note"] for n in str(s["note"]).split("; ")]
    kept = [n for n in notes if n.startswith(("import: ", "fields outside the allowlist"))]
    left_out = [
        f"{capability}: {count} record(s) left out, {reason}"
        for (capability, reason), count in sorted(ctx.book.excluded.items())
    ]
    return list(dict.fromkeys([*kept, *left_out]))


def announce(ctx: RunContext, package: ApprovalPackage) -> None:
    ctx.trace.emit("conclusion", **conclusion_of(package))
    detail = {"revision": package.identity.revision, "fingerprint": package.fingerprint}
    ctx.trace.emit("package_published", detail=detail)


def already_published(ctx: RunContext, run_id: str) -> ApprovalPackage | None:
    with ctx.engine.connect() as connection:
        content = connection.execute(
            text("select content from packages where run_id = :r"), {"r": run_id}
        ).scalar_one_or_none()
        if content is None:
            return None
        told = connection.execute(
            text("select count(*) from run_events where run_id = :r and type = 'package_published'"),
            {"r": run_id},
        ).scalar_one()
    package = ApprovalPackage.model_validate(content)
    if not told:
        announce(ctx, package)
    return package


async def prepare(
    ctx: RunContext, state: WorkflowState, deps: Deps, parent_revision: int | None = None
) -> ApprovalPackage:
    ctx.trace.stage = "prepare"
    if (published := already_published(ctx, state.run_id)) is not None:
        return published
    ctx.trace.emit("stage_started", question="Is the package complete and safe to publish?")
    for source in ctx.source_outcomes:
        if source["outcome"] in {"unavailable", "timeout", "denied", "partial", "pagination_incomplete"}:
            state.gap(f"{source['capability']} on {source['resource']} — {source['outcome']}")
    try:
        info = await deps.model.info()
    except ModelUnavailable:
        state.mark_degraded("Inference metadata unavailable at export")
        info = ModelInfo("unavailable", "unknown", None, {})
    state.severity = settled_severity(state)
    diagnosis = diagnosis_of(state)
    statement, grade = diagnosis.root_cause_statement, diagnosis.cause_grade
    signal = [
        i
        for i in state.locations.get("trigger_evidence_ids", [])
        if i in ctx.book.items or i in ctx.book.derivations
    ]
    diagnosis.leads = await suggest_leads(ctx, state, deps)
    diagnosis.narrative = await narrate(ctx, state, deps, statement, signal)

    if not settled(diagnosis.narrative, diagnosis.claims, grade, statement, ctx.book):
        state.mark_degraded("the summary did not match the validated claims; the claims' own words are used")
        diagnosis.narrative = rule_narrative(diagnosis.claims, grade, statement, signal)
    records = sorted(ctx.book.items.values(), key=lambda e: int(e.evidence_id[1:]))
    derivations = sorted(ctx.book.derivations.values(), key=lambda d: int(d.derivation_id[1:]))
    planner_results(state, records, diagnosis.claims)
    with ctx.engine.connect() as connection:
        revision = connection.execute(
            text("select coalesce(max(revision), 0) + 1 from packages where incident_id = :i"),
            {"i": state.incident_id},
        ).scalar_one()
    input_fingerprint = canonical_hash(
        {
            "evidence": [(e.evidence_id, e.sha256) for e in records],
            "cutoff": state.data_cutoff.isoformat(),
            "playbooks": deps.registry.hashes(),
            "prompts": deps.prompts.hashes(),
            "model": info.digest,
        }
    )
    config = ctx.settings.model
    budget = ctx.budget

    def comparison_point(key: str) -> dict[str, Any] | None:
        record = ctx.book.items.get(state.comparison.get(key, ""))
        if not record:
            return None
        return {
            "evidence_id": record.evidence_id,
            **{k: record.values.get(k) for k in ("run_id", "task", "batch", "status", "code_revision")},
        }

    if state.follow_up_question and revision > 1:
        parent_revision = revision - 1
    rec = state.recommendation
    if rec and rec.proposed_change:
        fc = fact_context(ctx, state)
        fc.patch_limit = ctx.settings.patch.max_changed_lines
        case = deciding_case(state, fc, deps)
        decision = decide(rec, case)
        if decision.outcome == "withheld":
            state.recommendation = withhold(rec, case.component, decision)
    assessment = challenged(ctx, state, deps)
    package = ApprovalPackage(
        identity=Identity(
            incident_id=state.incident_id,
            run_id=state.run_id,
            revision=revision,
            parent_revision=parent_revision,
            milestone=ctx.settings.milestone,
            environment=state.environment,
            input_fingerprint=input_fingerprint,
            data_cutoff=state.data_cutoff,
            created_at=utcnow(),
            degraded=state.degraded,
            degraded_reasons=state.degraded_reasons,
            reasoning="model" if any(r.status == "used" for r in state.ai_roles) else "rules_only",
            follow_up_question=state.follow_up_question,
            input_source=InputSource(**state.input_source) if state.input_source else InputSource(),
        ),
        observation=observation_of(state),
        investigation=Investigation(
            timeline=state.timeline,
            last_good_run=comparison_point("healthy_evidence"),
            first_bad_run=comparison_point("failing_evidence"),
            observed_differences=state.observed_differences,
            edges=edges_of(state),
            handles={h.handle: h.display_name for h in ctx.book.handles.values()},
            dependencies=dependencies_of(state, ctx.book),
            impact=state.impact,
            hypotheses=state.hypotheses,
            loops=state.loops,
            stop_reason=state.stop_reason,
            coverage_gaps=state.coverage_gaps,
            coverage_notes=coverage_notes(ctx),
            skipped_checks=state.skipped_checks,
            history_hints=state.history_hints,
        ),
        diagnosis=diagnosis,
        knowledge=knowledge_of(state, ctx.book),
        ai_contribution=contribution_of(
            state, not isinstance(deps.model, DisabledModelClient), info.name, info.digest
        ),
        evidence=EvidenceSection(records=records, derivations=derivations),
        recommendation=state.recommendation,
        challenge=assessment,
        prevention=state.prevention,
        run_declaration=RunDeclaration(
            model_name=info.name,
            model_digest=info.digest,
            ollama_version=info.server_version,
            prompt_hashes=deps.prompts.hashes(),
            prompt_versions=deps.prompts.versions(),
            playbook_versions=deps.registry.versions(),
            seed=config.seed,
            sampling={
                "temperature": config.temperature,
                "num_ctx": config.num_ctx,
                "thinking": config.thinking,
            },
            tokens={"input": budget.state.input_tokens_used, "output": budget.state.output_tokens_used},
            token_counts=token_counts(budget.state),
            model_calls=budget.state.model_calls_used,
            model_calls_completed=budget.state.model_calls_completed,
            model_calls_failed=budget.state.model_calls_failed,
            repairs=budget.repairs,
            source_calls=budget.source_calls_by_capability,
            cache_hits=budget.state.cache_hits,
            retries=budget.state.retries,
            denials=budget.state.denials,
            elapsed_s=round(budget.elapsed(), 1),
            model_time_s=round(budget.model_seconds, 1),
            resources=used(budget, info.memory),
            coverage_gaps=state.coverage_gaps,
            external_services=[info.external] if info.external else [],
            cost_basis=f"billed by the account at {info.external}; everything else ran locally"
            if info.external
            else "local compute only; no external service",
            trace_reference=f"/api/v1/runs/{state.run_id}/trace",
        ),
    )
    if parent_revision:
        with ctx.engine.connect() as connection:
            reviewed = connection.execute(
                text("select content from packages where incident_id=:i and revision=:r"),
                {"i": state.incident_id, "r": parent_revision},
            ).scalar_one()
        current = json.loads(package.model_dump_json())
        reads = {
            (read["capability"], read["resource"])
            for read in reads_of(ctx.engine, state.run_id)
            if read["outcome"] in ANSWERED
        }
        changed = what_changed(reviewed, current, reads)
        package.identity.what_changed = changed
        package.identity.follow_up_basis = follow_up_basis(reviewed, current)
        package.identity.follow_up_answer = follow_up_answer(
            state.follow_up_question or "", reviewed, current, changed
        )
    found: list[str] = []
    dumped = screen(json.loads(package.model_dump_json()), found)
    if found:
        fields = ", ".join(sorted(set(found))[:10])
        dumped["identity"]["degraded"] = True
        dumped["identity"]["degraded_reasons"].append(
            f"{len(found)} value(s) withheld at the final privacy screen in: {fields}"[:400]
        )
        package = readable_advice(ApprovalPackage.model_validate(dumped))
        dumped = json.loads(package.model_dump_json())
    check_citations(package)
    package.fingerprint = fingerprint_of(dumped)
    with ctx.engine.begin() as connection:
        connection.execute(
            text("select set_config('tracer.lease_token', :t, true)"), {"t": ctx.trace.lease_token}
        )
        connection.execute(
            text(
                "insert into packages (incident_id, revision, run_id, fingerprint, content)"
                " values (:i, :r, :run, :f, cast(:c as jsonb))"
            ),
            {
                "i": state.incident_id,
                "r": revision,
                "run": state.run_id,
                "f": package.fingerprint,
                "c": package.model_dump_json(),
            },
        )
        summary = {
            "signal_count": len(package.observation.alerts) or 1,
            "service_due": state.lateness.get("due_at"),
            "component": package.observation.locations.first_failing_component,
            "headline": headline_of(package.diagnosis.root_cause_statement),
        }
        connection.execute(
            text(
                "update incidents set current_revision = :r, summary=summary || cast(:s as jsonb) where incident_id = :i"
            ),
            {"r": revision, "i": state.incident_id, "s": json.dumps(summary)},
        )
        connection.execute(
            text(
                "insert into usage (run_id, data) values (:r, cast(:d as jsonb)) on conflict (run_id) do update set data = excluded.data"
            ),
            {"r": state.run_id, "d": json.dumps(usage_of(ctx, state, package.run_declaration))},
        )
    announce(ctx, package)
    return package

import asyncio
import json
import re
import time
from typing import Any

from tracer.common.logging import get_logger
from tracer.domain.base import Grade, Verdict
from tracer.domain.package import AiRole, Attempt, RoleDecision
from tracer.domain.reasoning import (
    ChangeKind,
    Guard,
    Recommendation,
    RecommendationStatus,
    Rehearsal,
    ResponseType,
)
from tracer.model.prompts import trusted
from tracer.model.schemas import AdviserOutput
from tracer.model.structured import attempt_of, call_structured, left_to_rules, model_fallback
from tracer.worker.analysis.advice import advice_conflicts, draft_text
from tracer.worker.analysis.eligibility import Case, decide, validation_of
from tracer.worker.analysis.equivalence import LABELS
from tracer.worker.analysis.facts import FactContext, FactResult, evaluate_all, mapped
from tracer.worker.analysis.guard import guard
from tracer.worker.analysis.patch import changed_lines, plan_rename, with_file
from tracer.worker.analysis.rehearse import rehearse, subject_of
from tracer.worker.context import RunContext
from tracer.worker.critic import Weighed, asked_first, disputed_case, offer, payload_of, weigh
from tracer.worker.deps import Deps
from tracer.worker.grading import grade_advice, in_short
from tracer.worker.grounding import NAMED_CHANGE, same_meaning, unsupported
from tracer.worker.privacy import fault
from tracer.worker.restate import denies, names_of
from tracer.worker.roles import reader_line, role_values
from tracer.worker.stages.investigate import fact_context
from tracer.worker.stages.safeguards import complete, lacking, withhold
from tracer.worker.stages.specifics import (
    Specifics,
    access_specifics,
    code_specifics,
    config_specifics,
    dependency_specifics,
    framework_specifics,
    owner_of,
    pipeline_specifics,
    provider_specifics,
    quality_specifics,
    sql_specifics,
)
from tracer.worker.stages.specifics_cause import BY_MECHANISM, application, limit_advice, owner, reader_place
from tracer.worker.state import WorkflowState

log = get_logger("worker.recommend")
PHASE_NOTE = "Remediation is outside the first-evaluation scope."
CHECK_VERB = re.compile(
    r"(?i)(?:(?:after|before|once|when|on|in)\b[^,.;]{0,80}, )?"
    r"(?:check|confirm|verify|compare|ensure|test|validate|monitor|reconcile|inspect|review)\b(?! passed| done| was| is)"
)
CHECK_LABEL = re.compile(
    r"(?i)^(?:proposed )?(?:validation |further )?(?:check|step|test)s?(?: \d+)?\s*[:\-]\s*"
)
EXECUTABLE = re.compile(r"(?i)(`|\$\(|\b(sudo|curl|wget|rm -|kubectl|gcloud|bq |psql|systemctl|ssh)\b)")
BY_CLASS = {
    "schema_contract": ResponseType.code_change,
    "sql_transformation": ResponseType.code_change,
    "infra_config": ResponseType.config_change,
    "auth_permissions": ResponseType.permission_review,
    "gcp_service": ResponseType.escalation,
    "api_dependency": ResponseType.wait_and_recheck,
    "data_quality": ResponseType.data_reconciliation,
    "framework_defect": ResponseType.escalation,
    "data_pipeline": ResponseType.escalation,
}
SPECIFICS = {
    "auth_permissions": access_specifics,
    "infra_config": config_specifics,
    "schema_contract": code_specifics,
    "sql_transformation": sql_specifics,
    "gcp_service": provider_specifics,
    "framework_defect": framework_specifics,
    "data_pipeline": pipeline_specifics,
    "data_quality": quality_specifics,
    "api_dependency": dependency_specifics,
}
MAX_TEXT = 900
LEAST_LEFT_S = 15


def specifics_for(fc: FactContext, failure_class: str, mechanism: str | None, component: str) -> Specifics:
    if mechanism in BY_MECHANISM:
        return BY_MECHANISM[mechanism](fc, component)
    if failure_class == "infra_config":
        return limit_advice(fc, component, config_specifics)
    if failure_class == "framework_defect":
        return application(fc, component, framework_specifics)
    return SPECIFICS[failure_class](fc, component) if failure_class in SPECIFICS else Specifics("")


def known_gaps(state: WorkflowState) -> str:
    named = [in_short(str(m)) for m in state.cause.get("missing", [])[:2]]
    return "; ".join(named) if named else "the records that would confirm the mechanism"


def holds(fc: FactContext, fact_id: str) -> bool:
    return fc.other(fact_id).holds is True


def cleared_by_retry(state: WorkflowState, fc: FactContext) -> bool:
    leading = next((h for h in state.hypotheses if h.hypothesis_id == state.cause.get("hypothesis_id")), None)
    return (
        state.verdict is Verdict.recovered
        and leading is not None
        and "retry_succeeded" in leading.expected_observations
        and holds(fc, "retry_succeeded")
    )


def cleared_recommendation(state: WorkflowState, fc: FactContext) -> Recommendation:
    component = str(state.locations.get("first_failing_component") or state.alerting_asset or "unknown")
    return Recommendation(
        response_type=ResponseType.monitor_review,
        scope=state.failure_class_final or "unknown",
        target=component,
        description=f"The failure of {component} cleared when a later retry succeeded, so no change is proposed. Watch the next batches; if the errors return, rerun the investigation.",
        status=RecommendationStatus.none,
        evidence_ids=fc.results["retry_succeeded"].evidence_ids,
        validation=[
            f"Proposed check: confirm that the next scheduled batch of {component} succeeds without retries"
        ],
        rollback="Nothing is changed by this advice.",
    )


def base_recommendation(state: WorkflowState, fc: FactContext) -> tuple[Recommendation, bool, bool]:
    failure_class = state.failure_class_final or "unknown"
    grade = Grade(state.cause.get("grade", "Low"))
    component = str(state.locations.get("first_failing_component") or "unknown")
    evidence = sorted(
        {i for c in state.claims if c.on_chain for i in c.supporting_ids}, key=lambda i: (i[0], int(i[1:]))
    )
    if grade is Grade.low or not state.cause.get("mechanism"):
        links = fc.warehouse_links()
        needs_job = bool(links) and all(link.status != "compatible" for link in links)
        requested = "the warehouse job record for the failing attempt" if needs_job else known_gaps(state)
        missing_records = (
            [requested, *state.cause.get("missing", [])] if needs_job else state.cause.get("missing", [])
        )
        return (
            Recommendation(
                response_type=ResponseType.collect_evidence,
                scope=failure_class,
                target=component,
                description=f"The cause of the failure of {component} is not established. Collect this before any change is proposed: {requested}.",
                status=RecommendationStatus.withheld_pending_evidence,
                withheld_reason="the cause grade is Low",
                prerequisites=missing_records[:6],
                evidence_ids=evidence,
                validation=["Proposed check: read the missing artifacts and rerun the investigation"],
                rollback="Nothing is changed by this advice.",
            ),
            False,
            False,
        )
    mechanism = state.cause.get("mechanism")
    found = specifics_for(fc, failure_class, mechanism, component)
    evidence = merged(evidence, found.evidence_ids)
    response = found.response or BY_CLASS.get(failure_class, ResponseType.escalation)
    target_verified = False
    semantics_verified = True
    target: str | dict[str, str | int] = component
    change = found.change
    replaced_field = mechanism == "field_changed_at_source_reader_unchanged"
    description = found.description
    before_after = None
    prerequisites: list[str] = []
    risks = ["The change has not been tested against production data.", *found.risks]
    validation = found.validation or [
        f"Proposed check: confirm that {component} succeeds for the affected batch after the change"
    ]
    rollback = found.rollback or (
        "If the next batch fails with a different error, hold publication, keep the last verified output marked stale and"
        " investigate the new error. If the change itself alters keys, row counts or totals, withdraw it, keep the last"
        " verified output and ask the owner to choose the next step; the state before the change is the one that failed."
    )
    status = RecommendationStatus.proposed_not_applied
    withheld = None
    prerequisites = [*prerequisites, *found.prerequisites]
    if found.missing or not found.description:
        response, status = ResponseType.collect_evidence, RecommendationStatus.withheld_pending_evidence
        withheld = found.missing or "no specific action is established from the records"
    if mechanism == "duplicate_keys_upstream" and holds(fc, "duplicate_keys_in_input"):
        response = ResponseType.escalation
    elif change is not None and change.kind is ChangeKind.code_patch:
        target_verified = holds(fc, "target_at_deployed_revision")
        target = {"file": f"{change.repository}:{change.file}" if change.repository else str(change.file)}
        target |= {"line": change.line} if change.line else {}
        target |= {"revision": change.revision or "deployed"}
    elif response is ResponseType.code_change and not replaced_field:
        reader, line = fc.roles.get("reader_file"), reader_line(fc)
        if reader and line:
            target = {
                "file": reader.display_name,
                "line": int(line),
                "revision": str(role_values(fc).get("reader_revision", "deployed")),
            }
    elif response is ResponseType.code_change:
        reader = fc.roles.get("reader_file")
        line = reader_line(fc)
        target_verified = (
            bool(reader)
            and holds(fc, "target_at_deployed_revision")
            and holds(fc, "reader_expects_removed_field")
        )
        if reader and target_verified and line:
            target = {
                "file": reader.display_name,
                "line": int(line),
                "revision": str(role_values(fc).get("reader_revision", "deployed")),
            }
        meaning = fc.other("semantics_verified")
        semantics_verified = meaning.holds is True
        evidence = merged(evidence, meaning.evidence_ids)
        old, new = str(meaning.detail.get("old") or "the replaced field"), meaning.detail.get("new")
        usable = mapped(fc)
        if usable and target_verified and line:
            made = plan_rename(fc, int(line), old, str(new), fc.patch_limit)
            change, edit = made.change, made.rewrite
            if change is None or edit is None:
                response, status = (
                    ResponseType.collect_evidence,
                    RecommendationStatus.withheld_pending_evidence,
                )
                withheld = f"no edit of this query can be shown to keep its output: {made.problem}"[:MAX_TEXT]
                description = f"{new} means the same as {old}, but {reader_place(fc)} needs an edit by its owner: {made.problem}."
                prerequisites.append(
                    f"The complete query of {component} with every column qualified by its input, or the list of output columns"
                    " its consumers need"
                )
            else:
                before_after = f"before: {edit.before}\nafter: {edit.after}"
                others = [str(n) for n in edit.changed if n != int(line)]
                also = (
                    f" Line{'s' if len(others) > 1 else ''} {', '.join(others)} of the same query read{'' if len(others) > 1 else 's'} it too and change{'' if len(others) > 1 else 's'} with it."
                    if others
                    else ""
                )
                description = f"Read the new field {new} where the query reads {old}; {edit.output}.{also}"
                if not semantics_verified:
                    found.stops.append(
                        f"Stop if the owner cannot confirm that {new} means the same as {old}, or if their values differ for the same keys."
                    )
                    description += f" The records name {new} as the replacement but do not prove that it means the same, so its owner has to confirm that first."
                    risks.append(
                        f"If {new} does not mean the same as {old}, the query runs and publishes wrong values that no job reports as an error."
                    )
            rollback = "If reconciliation fails, withhold the new partition and keep the last verified output marked stale. Restore a compatible reader and producer together before retrying."
        elif not usable:
            response, status = ResponseType.collect_evidence, RecommendationStatus.withheld_pending_evidence
            withheld, description, needed = unproven_meaning(fc, meaning, old, str(new or ""), component)
            rollback = "Nothing is changed by this advice."
            prerequisites += needed
        risks.append(
            "Replaying the affected batch can duplicate or partially overwrite output; check the output for existing rows first."
        )
        unit = documented_unit(fc)
        unit_said = f" in {unit}" if unit and usable else ""
        reconcile = f"Proposed check: reconcile keys, duplicate keys, row counts, null rates and totals{unit_said} against the same source batch and verify the output schema"
        if status is RecommendationStatus.withheld_pending_evidence:
            risks = ["Guessing the edit can publish wrong values that no job reports as an error."]
            validation = [
                f"Proposed check: compare {new or 'the new field'} with the value {old} had for the same keys in the last good batch",
                reconcile,
            ]
            rollback = "Nothing is changed by this advice."
        else:
            validation.append(reconcile)
    if status is RecommendationStatus.withheld_pending_evidence:
        rollback = (
            "Keep the last verified output marked stale. Reassess when the requested records are available."
        )
        if withheld and not prerequisites:
            prerequisites.append(withheld)
        before_after = None
    return (
        Recommendation(
            response_type=response,
            scope=failure_class,
            target=target,
            description=description,
            before_after=before_after,
            proposed_change=with_file(change, fc)
            if status is RecommendationStatus.proposed_not_applied
            else None,
            status=status,
            risks=risks,
            validation=validation,
            rollback=rollback,
            prerequisites=prerequisites,
            stop_conditions=found.stops if status is RecommendationStatus.proposed_not_applied else [],
            evidence_ids=merged(
                merged(evidence, change.evidence_ids if change is not None else []),
                records_of_named_changes(fc, description),
            ),
            withheld_reason=withheld,
            owner=owner_of(fc, change.resource if change is not None and change.resource else component)
            or owner_of(fc, component),
        ),
        target_verified,
        semantics_verified,
    )


def records_of_named_changes(fc: FactContext, description: str) -> list[str]:
    named = {ref.rstrip(".").casefold() for ref in NAMED_CHANGE.findall(description)}
    return sorted(
        item.evidence_id
        for item in fc.book.items.values()
        if item.source_type == "deployment_event" and str(item.values.get("deploy_id")).casefold() in named
    )


def documented_unit(fc: FactContext) -> str | None:
    properties = fc.other("semantics_verified").detail.get("properties") or {}
    unit = properties.get("unit", {}).get("before")
    return str(unit) if unit else None


def validate_recommendation(rec: Recommendation, max_lines: int) -> list[str]:
    problems = []
    texts = [
        rec.description,
        rec.before_after or "",
        rec.rollback,
        *rec.risks,
        *rec.validation,
        *rec.prerequisites,
        *rec.stop_conditions,
    ]

    texts[1] = re.sub(r"`(\w+)`", r"\1", texts[1])
    if any(EXECUTABLE.search(t) for t in texts):
        problems.append("contains an executable action")
    if any(len(t) > MAX_TEXT for t in texts):
        problems.append("text exceeds the size limit")
    if rec.before_after and rec.before_after.count("\n") + 1 > max_lines:
        problems.append("before and after text exceeds the change size limit")
    if rec.proposed_change and len(changed_lines(rec.proposed_change.diff.splitlines())) > 2 * max_lines:
        problems.append("the proposed change exceeds the change size limit")
    if any(not v.lower().startswith("proposed check") for v in rec.validation):
        problems.append("validation steps must be written as proposed checks")
    if (
        rec.status is RecommendationStatus.proposed_not_applied
        and rec.response_type is ResponseType.code_change
        and not isinstance(rec.target, dict)
    ):
        problems.append("a code change needs a verified target at the deployed revision")
    return problems


def as_proposed(step: str) -> str | None:
    body = CHECK_LABEL.sub("", step.strip())
    return f"Proposed check: {body[:1].lower()}{body[1:]}" if CHECK_VERB.match(body) else None


def wording_effect(before: Recommendation, after: Recommendation, dropped: int) -> str:
    parts = []
    if after.description != before.description:
        parts.append("reworded the action")
    if after.rollback != before.rollback:
        parts.append("reworded the rollback")
    for name, count in (
        ("risk", len(after.risks) - len(before.risks)),
        ("check", len(after.validation) - len(before.validation)),
    ):
        if count:
            parts.append(f"added {count} {name}{'s' if count > 1 else ''}")
    said = ", ".join(parts) or "added nothing to the rules' advice"
    return said + (f"; {dropped} of its steps left out, not a check" if dropped else "")


async def refine(
    ctx: RunContext,
    state: WorkflowState,
    deps: Deps,
    rec: Recommendation,
    max_lines: int,
    case: Case | None = None,
) -> tuple[Recommendation, Grade | None, Weighed | None]:
    if left_to_rules(
        deps.model, ctx.settings.model.use, state, "adviser", "not asked: the rules worded the advice"
    ):
        return rec, None, None
    offered = offer(ctx, state, decide(rec, case)) if case else None
    payload: dict[str, Any] = {
        "verified_conclusions": [
            c.statement for c in state.claims if c.on_chain and c.status.value == "established"
        ],
        "draft": {
            **rec.model_dump(
                mode="json",
                exclude={
                    "evidence_ids",
                    "response_type",
                    "status",
                    "scope",
                    "proposed_change",
                    "affected_components",
                    "exposure",
                    "acceptance",
                    "stop_conditions",
                    "validation_status",
                    "schema_version",
                    "advice_grade",
                    "decision",
                    "rehearsal",
                    "phase_note",
                    "withheld_reason",
                },
            ),
            "trial": rec.rehearsal.summary if rec.rehearsal else None,
            "response_type": trusted(rec.response_type.value) if rec.response_type else None,
            "status": trusted(rec.status.value),
            "scope": trusted(rec.scope),
        },
        **(payload_of(offered, ctx) if offered else {}),
    }
    result = await call_structured(
        deps.model,
        deps.prompts,
        ctx.budget,
        ctx.trace,
        "adviser",
        payload,
        AdviserOutput,
        "How should the advice be worded?",
    )
    if result.value is None:
        model_fallback(state, "adviser", result, "recommendation worded by rules")
        return rec, None, None
    verdict = weigh(result, offered, case.component, rec.owner) if offered and case else None
    if verdict:
        ctx.trace.emit(
            "model_reconsidered",
            question="Which premise of the change is the weakest?",
            outcome=verdict.attempt.status,
            evidence_ids=verdict.attempt.cited_evidence,
            detail={
                "reason": verdict.attempt.consequence,
                "premise": verdict.attempt.model_choice,
                "verdict": verdict.attempt.verdict,
            },
        )

    def attempts(consequence: str, refused: list[str] | None = None) -> list[Attempt]:
        worded = attempt_of("word_advice", result, rejected=refused or [], consequence=consequence)
        if refused:
            worded = worded.model_copy(update={"status": "rejected"})
        return [worded, verdict.attempt] if verdict else [worded]

    proposal = result.value
    cited = [ctx.book.items[i].values for i in rec.evidence_ids if i in ctx.book.items]
    components = {h.display_name for h in ctx.book.handles.values()}
    conflicts = advice_conflicts(rec, proposal, components, cited)
    if conflicts:
        ctx.trace.emit("claim_rejected", detail={"adviser_output_rejected": conflicts[:6]})
        state.mark_degraded("adviser output contradicted the verified advice; deterministic advice used")
        state.ai_roles.append(
            AiRole(
                role="adviser",
                status="rejected",
                summary="output contradicted the verified advice; recommendation worded by rules",
                rejected=1,
                details={"problems": conflicts[:6]},
                decision=RoleDecision(
                    rejected=[{"proposal": "adviser output", "reason": c} for c in conflicts[:6]],
                    reason="action, target, scope, before and after, evidence and status are fixed by the rules",
                    effect="none; the rule-built advice was kept",
                    attempts=attempts("none; the rule-built advice was kept", conflicts[:6]),
                ),
            )
        )
        return rec, None, verdict

    names = names_of(ctx.book, state.claims)
    records = (
        f"{draft_text(rec)} {json.dumps(cited, default=str)} {' '.join(c.statement for c in state.claims)}"
    )
    known_words = f"{records} {' '.join(names)}"

    def fair(text: str) -> bool:
        return denies(text, state.claims, names) is None and unsupported(text, known_words) is None

    steps = [as_proposed(step) if fair(step) else None for step in proposal.validation]
    risks = [risk for risk in proposal.risks if fair(risk)]
    kept, dropped = [s for s in steps if s], steps.count(None) + len(proposal.risks) - len(risks)

    conclusions = " ".join(c.statement for c in state.claims)
    same_action = proposal.description and same_meaning(proposal.description, rec.description, conclusions)
    same_undo = proposal.rollback and same_meaning(
        proposal.rollback, rec.rollback, f"{rec.description} {conclusions}"
    )
    known = {r.strip(" .").lower() for r in rec.risks}
    refined = rec.model_copy(
        update={
            "description": proposal.description[:MAX_TEXT] if same_action else rec.description,
            "risks": [*rec.risks, *[r for r in risks if r.strip(" .").lower() not in known]][:8],
            "validation": list(dict.fromkeys([*rec.validation, *kept]))[:8],
            "rollback": proposal.rollback if same_undo else rec.rollback,
            "owner": rec.owner,
        }
    )
    problems = validate_recommendation(refined, max_lines)
    if problems:
        ctx.trace.emit("claim_rejected", detail={"adviser_output_rejected": problems})
        state.mark_degraded("adviser output failed validation; deterministic advice used")
        state.ai_roles.append(
            AiRole(
                role="adviser",
                status="rejected",
                summary="wording failed validation; recommendation worded by rules",
                rejected=1,
                details={"problems": problems[:6]},
                decision=RoleDecision(
                    rejected=[{"proposal": "adviser wording", "reason": p} for p in problems[:6]],
                    reason="the refined advice failed validation",
                    effect="none; the rule-built advice was kept",
                    attempts=attempts("none; the rule-built advice was kept", problems[:6]),
                ),
            )
        )
        return rec, None, verdict
    effect = wording_effect(rec, refined, dropped)
    state.ai_roles.append(
        AiRole(
            role="adviser",
            status="used",
            summary=f"{effect}; type, target and status stay as the rules set them",
            accepted=1,
            rejected=dropped,
            details={"proposed_grade": proposal.proposed_grade},
            decision=RoleDecision(
                result_ids=list(rec.evidence_ids),
                accepted=["wording"],
                rejected=[
                    {
                        "proposal": "a risk or a check",
                        "reason": "it does not read as one, or no record supports it",
                    }
                ]
                * dropped,
                reason="the refined advice passed validation with type, target and status unchanged",
                effect=effect,
                attempts=attempts(effect),
            ),
        )
    )
    return refined, Grade(proposal.proposed_grade), verdict


def merged(first: list[str], second: list[str]) -> list[str]:
    return sorted({*first, *second}, key=lambda i: (i[0], int(i[1:])))


def unproven_meaning(
    fc: FactContext, meaning: FactResult, old: str, new: str, component: str
) -> tuple[str, str, list[str]]:
    where = reader_place(fc) or component
    table = fc.input_name() or "the input"
    asked = owner(fc, table)
    reason = str(meaning.note or "the meaning of the replacement is not documented")
    differs = meaning.holds is False
    open_dimensions = [
        LABELS[name]
        for name, result in (meaning.detail.get("properties") or {}).items()
        if name in LABELS and result["standing"] != "equal"
    ]
    missing = ", ".join(open_dimensions) or "the business definition and continuity of the two fields"
    heir = f"{new}, documented as its replacement," if new else "any other field"
    added = ", ".join(str(n) for n in meaning.detail.get("added") or [])
    arrived = (
        f" {table} now also has {added}, which the last good batch did not have." if added and not new else ""
    )
    verdict = (
        f"{heir} does not have the same meaning: {reason}. Reading one as the other would change the values that {component} publishes."
        if differs
        else f"it is not proven that {heir} means the same: {reason}."
    )
    description = (
        f"{where} still reads {old}, which {table} no longer has, and {verdict[:1].lower()}{verdict[1:]}"
        f"{arrived} No edit is proposed. Ask {asked} "
        + (
            "how the two fields relate and which meaning the output must keep."
            if differs
            else f"to document {missing} in the contract of {table}."
        )
    )
    disputed = [
        str(p["reason"])
        for p in (meaning.detail.get("properties") or {}).values()
        if p["standing"] == "disagrees"
    ]
    if new and disputed and not differs:
        needed = [
            f"A mapping approved by the owner of {table} from {new or 'the replacement'} to {old}, or the values of both"
            " fields for the same keys"
        ]
        stated = "is not proven equal to"
        return (
            f"the meaning of the replacement field {stated} {old}: {reason}"[:MAX_TEXT],
            f"{description[: description.rindex('Ask ')]}Ask {asked} for an approved mapping between the two fields, or"
            " for the values of both for the same keys."[:MAX_TEXT],
            needed,
        )
    needed = [
        f"The contract in force for the healthy batch defining {old}, including {missing}",
        f"The contract in force for the failing batch defining the replacement of {old}, including {missing}",
    ]
    if differs:
        needed = [
            f"A documented rule from the owner of {table} for turning the new values into the old meaning"
        ]
    stated = "differs from" if differs else "is not proven equal to"
    return (
        f"the meaning of the replacement field {stated} {old}: {reason}"[:MAX_TEXT],
        description[:MAX_TEXT],
        needed,
    )


def deciding_case(state: WorkflowState, fc: FactContext, deps: Deps) -> Case:
    leading = next((h for h in state.hypotheses if h.hypothesis_id == state.cause.get("hypothesis_id")), None)
    return Case(
        fc,
        state.claims,
        Grade(state.cause.get("grade", "Low")),
        str(state.locations.get("first_failing_component") or state.alerting_asset or "the component"),
        deps.registry.policy_for(leading.source if leading else None),
        leading.mechanism if leading else None,
        tuple(h for h in state.hypotheses if leading and h.related_to == leading.hypothesis_id),
    )


def settle(
    rec: Recommendation, case: Case, unit: str | None, state: WorkflowState, most: int
) -> Recommendation:
    decision = decide(rec, case)
    if decision.outcome == "proposed":
        rec = complete(rec, case.fc, unit, decision)
        problems = [*lacking(rec), *validate_recommendation(rec, most)]
        if not problems:
            return rec.model_copy(update={"decision": decision})
        decision = decision.model_copy(update={"outcome": "withheld", "reasons": problems})
    if rec.status is RecommendationStatus.withheld_pending_evidence:
        reasons = decision.reasons or [rec.withheld_reason or "the evidence is not sufficient"]
        return rec.model_copy(update={"decision": decision.model_copy(update={"reasons": reasons})})
    return withhold(rec, case.component, decision)


async def rehearsal_of(ctx: RunContext, rec: Recommendation, fc: FactContext) -> Recommendation:
    if rec.proposed_change is None:
        return rec
    if subject_of(fc, rec.proposed_change) is None:
        return rec.model_copy(update={"validation_status": validation_of(None)})
    if ctx.budget.remaining_s() < LEAST_LEFT_S:
        left = Rehearsal(status="unavailable", summary="The change was not rehearsed: no time was left.")
        ctx.trace.emit("change_rehearsed", outcome="skipped", detail={"summary": left.summary})
        return rec.model_copy(
            update={"rehearsal": left, "validation_status": validation_of(left, skipped=True)}
        )
    started = time.monotonic()
    tried = await asyncio.to_thread(rehearse, fc, rec.proposed_change)
    if tried is None:
        return rec.model_copy(update={"validation_status": validation_of(None)})
    ctx.trace.emit(
        "change_rehearsed",
        question="Does the changed query work on made-up rows?",
        outcome=tried.status,
        duration_ms=round((time.monotonic() - started) * 1000),
        evidence_ids=tried.evidence_ids,
        detail={"summary": tried.summary, "steps": [f"{s.title}: {s.outcome}" for s in tried.steps]},
    )
    return rec.model_copy(update={"rehearsal": tried, "validation_status": validation_of(tried)})


def guard_of(ctx: RunContext, state: WorkflowState, fc: FactContext) -> Guard | None:
    fc.anomaly = ctx.settings.anomaly
    tried = state.recommendation.rehearsal if state.recommendation else None
    try:
        found = guard(fc, state.cause.get("mechanism"), Grade(state.cause.get("grade", "Low")), tried)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        log.error("guard failed", run_id=state.run_id, **fault(error))
        return None
    if found is not None:
        ctx.trace.emit(
            "check_replayed",
            question="Which check would have caught this earlier?",
            outcome=found.kind,
            evidence_ids=found.evidence_ids,
            detail={"summary": found.summary, "rule": found.rule},
        )
    return found


async def recommend(ctx: RunContext, state: WorkflowState, deps: Deps) -> WorkflowState:
    ctx.trace.stage = "recommend"
    ctx.trace.emit("stage_started", question="What should the reviewer do next?")
    if ctx.settings.milestone == 1:
        state.recommendation = Recommendation(
            status=RecommendationStatus.none,
            phase_note=PHASE_NOTE,
            description="Remediation is not part of this evaluation phase.",
        )
    elif state.verdict is Verdict.false_alarm:
        state.recommendation = Recommendation(
            response_type=ResponseType.monitor_review,
            scope="alert rule review",
            target=state.alerting_asset or "unknown",
            description=f"No incident: {state.verdict_reason}. Review whether the alert rule matches the delivery policy.",
            status=RecommendationStatus.none,
            evidence_ids=state.locations.get("trigger_evidence_ids", []),
            validation=["Proposed check: compare the alert rule threshold with the delivery policy"],
            rollback="Nothing is changed by this advice.",
        )
    elif not state.diagnosable():
        state.recommendation = Recommendation(
            response_type=ResponseType.collect_evidence,
            description="The alert could not be resolved to readable evidence. Confirm access to the affected resource.",
            status=RecommendationStatus.withheld_pending_evidence,
            withheld_reason=state.verdict_reason or "insufficient evidence",
            validation=["Proposed check: confirm the affected resource is mounted and readable"],
            rollback="Nothing is changed by this advice.",
        )
    else:
        fc = fact_context(ctx, state)
        fc.patch_limit = ctx.settings.patch.max_changed_lines
        evaluate_all(fc)
        if cleared_by_retry(state, fc):
            state.recommendation = cleared_recommendation(state, fc)
            ctx.trace.emit("stage_completed", detail={"response_type": "monitor_review", "status": "none"})
            state.next_stage = "prepare"
            return state
        rec, target_ok, semantics_ok = base_recommendation(state, fc)
        max_lines = ctx.settings.patch.max_changed_lines
        proposed: Grade | None = None
        verdict: Weighed | None = None
        case = deciding_case(state, fc, deps)
        allowed = decide(rec, case).outcome == "proposed"
        if allowed and rec.status is RecommendationStatus.proposed_not_applied:
            rec = await rehearsal_of(ctx, rec, fc)
            rec, proposed, verdict = await refine(ctx, state, deps, rec, max_lines, case)
            case = disputed_case(case, verdict)
        rec = settle(rec, case, documented_unit(fc), state, max_lines)
        rec = asked_first(rec, verdict.ask_first if verdict else None)
        grade = grade_advice(Grade(state.cause.get("grade", "Low")), target_ok, semantics_ok, proposed)
        state.recommendation = rec.model_copy(update={"advice_grade": grade.value})
        state.prevention = guard_of(ctx, state, fc)
    ctx.trace.emit(
        "stage_completed",
        detail={
            "response_type": state.recommendation.response_type,
            "status": state.recommendation.status.value,
        },
    )
    state.next_stage = "prepare"
    return state

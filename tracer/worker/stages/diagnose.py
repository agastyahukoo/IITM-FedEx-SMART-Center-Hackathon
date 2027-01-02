from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any

from tracer.common.timeutil import iso, parse_ts
from tracer.domain.base import Grade, Verdict
from tracer.domain.evidence import Evidence
from tracer.domain.package import AiRole, ImpactItem, LoopEntry, RoleDecision
from tracer.domain.reasoning import Claim, ClaimKind, Hypothesis, HypothesisStatus
from tracer.gateway.catalog import ASSET_TYPES
from tracer.model.prompts import trusted
from tracer.model.schemas import DiagnosticianOutput
from tracer.model.structured import attempt_of, call_structured, left_to_rules, model_fallback
from tracer.worker.analysis.consumption import confirms, consumed_at, earlier_failure
from tracer.worker.analysis.facts import (
    CHANGE_FACTS,
    FACTS,
    SECOND_HAND_FACTS,
    FactContext,
    FactResult,
    change_kind,
    evaluate_all,
    in_force_since,
    undated_snapshots,
)
from tracer.worker.analysis.facts_changes import Candidate, candidate_changes, initiating_detail
from tracer.worker.analysis.facts_symptoms import SYMPTOM_FACTS
from tracer.worker.analysis.runs import attempts_for, corroborating, disputing
from tracer.worker.analysis.severity import (
    ImpactAsset,
    assess_severity,
    criticality_of,
    stated_severity,
)
from tracer.worker.analysis.traversal import build_graph, downstream
from tracer.worker.book import EvidenceBook
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.grading import CauseGrade, grade_cause, pick_leading
from tracer.worker.grounding import unsupported
from tracer.worker.relations import severity_factors
from tracer.worker.restate import FLAGGED, SYSTEM_ID, denies, names_of, recorded, sentences
from tracer.worker.roles import reader_line, role_values
from tracer.worker.stages.common import merge_lineage
from tracer.worker.stages.investigate import fact_context, match_history
from tracer.worker.state import WorkflowState
from tracer.worker.validator import (
    ValidationContext,
    independent_origins,
    source_text,
    strongest_rival,
    validate_claims,
)

MECHANISM_FACTS = (
    "changed_setting_governs_error",
    "input_batch_absent",
    "expected_run_absent",
    *SYMPTOM_FACTS,
    "dependency_rejected_request",
    "schema_field_type_changed",
    "schema_field_became_optional",
    "input_volume_jump",
    "joined_input_gained_same_name",
    "input_gained_field",
    "reader_takes_every_field",
    "query_change_fits_anomaly",
    "output_anomaly_with_normal_input",
    "failure_references_removed_field",
    "failure_names_field_absent_from_input",
    "rate_limit_events_seen",
    "input_missing_or_incomplete",
    "permission_denied_error",
    "connection_failure_error",
    "resource_limit_error",
    "stack_trace_in_error",
    "duplicate_keys_in_input",
    "source_profile_anomaly",
    "batch_written_more_than_once",
    "failure_after_successful_upstream",
    "upstream_finished_after_start",
    "publish_skipped_by_upstream_failure",
)
REPORTED = {*SYMPTOM_FACTS, "resource_limit_error"}
INPUT_FACTS = {"input_volume_jump", "input_gained_field", "joined_input_gained_same_name"}
MAX_RETURNS = 2

SAYS_MORE = {
    "unknown_field_error": "failure_references_removed_field",
    "program_error": "stack_trace_in_error",
}
LIES_IN_CODE = {"schema_contract", "sql_transformation", "framework_defect"}
MODEL_EVIDENCE = 18
IMPACT_TYPES = {"dashboard", "extract"}
MOST_USERS = 6


def describe_change(values: dict[str, Any]) -> str:
    ref = values.get("deploy_id") or "a change"
    target = values.get("target")
    if values.get("kind") == "identity":
        what = values.get("permission") or "an entitlement"
        on = f" on {values['resource']}" if values.get("resource") else ""
        who = f" for {values['identity']}" if values.get("identity") else ""
        return f"Change {ref} {values.get('change') or 'changed'} {what}{on}{who}"
    if values.get("setting"):
        before, after = values.get("previous_value"), values.get("new_value")
        values_text = f" from {before} to {after}" if before is not None and after is not None else ""
        return f"Change {ref} set {values['setting']} on {target}{values_text}"
    if str(values.get("kind") or "").lower() == "commit" and values.get("revision"):
        files = ", ".join(str(f) for f in values.get("files") or []) or f"the code of {target}"
        about = f" (“{values['summary']}”)" if values.get("summary") else ""
        return f"Commit {values['revision']}{about} changed {files}"
    if values.get("revision"):
        previous = f" (previously {values['previous_revision']})" if values.get("previous_revision") else ""
        return f"{target} deployed revision {values['revision']}{previous}{initiating_detail(values)}"
    summary = f": {values['summary']}" if values.get("summary") else ""
    return f"Change {ref} to {target}{summary}"


def trigger_gap(
    leading: Hypothesis | None, results: dict[str, FactResult], candidates: list[Candidate]
) -> str | None:
    observations = [*leading.trigger_observations, *leading.expected_observations] if leading else []
    if leading is None or any(
        f in CHANGE_FACTS and (r := results.get(f)) and r.holds is True for f in observations
    ):
        return None
    for fact_id in leading.trigger_observations:
        if (result := results.get(fact_id)) is not None and result.note:
            return f"What set it off is not established: {result.detail.get('brief') or result.note}."
    if candidates:
        change = candidates[-1]
        return (
            f"What led to it is not confirmed; a change to {change.record.values.get('target')} is listed"
            " under open questions as the first thing to check."
        )
    for fact_id in [*leading.expected_observations, *leading.contradicting_observations]:
        if fact_id in CHANGE_FACTS and (result := results.get(fact_id)) and result.holds is not True:
            reason = result.note or "no record shows it"
            claim = FACTS[fact_id].description.rstrip(".")
            return f"Not established that {claim[0].lower()}{claim[1:]}: {reason}."
    if leading.expected_observations[0] in SYMPTOM_FACTS and not {*CHANGE_FACTS, *INPUT_FACTS} & set(
        leading.expected_observations
    ):
        return "What led to it is not established: no recorded change to this workload in the window explains it."
    return None


def when(cause: datetime | None, effect: datetime | None, event: str = "the failure") -> str:
    if cause is None or effect is None or cause > effect:
        return " before the failure."
    minutes = round((effect - cause).total_seconds() / 60)
    if minutes < 1:
        return f" before {event}."
    gap = f"{minutes} minutes" if minutes < 120 else f"{round(minutes / 60)} hours"
    return f", {'1 minute' if minutes == 1 else gap} before {event}."


def unique(ids: list[str]) -> list[str]:
    return sorted(set(ids), key=lambda i: (i[0], int(i[1:])))


class ClaimBuilder:
    def __init__(
        self, book: EvidenceBook, state: WorkflowState, fc: FactContext, leading: Hypothesis | None
    ) -> None:
        self.book, self.state, self.fc, self.leading = book, state, fc, leading
        self.claims: list[Claim] = []
        run = fc.failing_run()
        self.failure_time: datetime | None = run.event_time if run else None

        self.effect = "the failing run started" if run and run.values.get("started_at") else "the failure"
        seen = state.locations.get("first_failing_time")
        if run is None and seen and state.signal_kind == "stalled_run":
            self.failure_time, self.effect = parse_ts(str(seen)), "the missing run was due"
        elif run is None and seen and (state.signal_kind == "metric_anomaly" or fc.service_failure()):
            self.failure_time = parse_ts(str(seen))

    def add(
        self,
        relation: str,
        subject: str | None,
        obj: str,
        kind: ClaimKind,
        supporting: list[str],
        **fields: object,
    ) -> Claim:
        statement = f"{subject or 'Observation'} {relation} {obj}"
        if relation == "failed":
            statement = f"{subject} {obj}"
        elif relation == "observed":
            statement = (
                f"{subject} — {obj}" if subject and obj[:1].islower() and kind is ClaimKind.computed else obj
            )
        elif relation == "caused":
            statement = f"{subject} This explains the {obj}."
        elif relation == "initiated":
            deployment = next(
                (
                    self.book.items[i]
                    for i in supporting
                    if i in self.book.items and self.book.items[i].source_type == "deployment_event"
                ),
                None,
            )
            cause, effect = fields.get("cause_time"), fields.get("effect_time")
            in_place = deployment is not None and deployment.values.get("time_basis")
            statement = (
                f"{describe_change(deployment.values)}. The failing run used the new value; no record says when"
                " it was changed."
                if deployment and in_place
                else describe_change(deployment.values)
                + when(
                    cause if isinstance(cause, datetime) else None,
                    effect if isinstance(effect, datetime) else None,
                    self.effect,
                )
                if deployment
                else f"A change preceded this failure. {obj}"
            )
        claim = Claim(
            claim_id=f"C{len(self.claims) + 1}",
            subject=subject,
            relation=relation,
            object=obj,
            kind=kind,
            supporting_ids=unique(supporting),
            statement=statement,
            **fields,
        )
        if claim.origin == "model" and (known := recorded(claim, self.book)[0]):
            claim = claim.model_copy(update={"statement": known, "kind": ClaimKind.observed})
        self.claims.append(claim)
        return claim

    def result(self, fact_id: str) -> FactResult | None:
        return self.fc.results.get(fact_id) if fact_id in self.fc.results else None

    def told_by(self, fact_id: str | None) -> bool:
        return fact_id is not None and (r := self.result(fact_id)) is not None and r.holds is True

    def in_words(self, fact_id: str, result: FactResult) -> str:
        text = result.says or FACTS[fact_id].description
        reported = {e.evidence_id for e, _ in self.fc.error_sources()}
        quote = self.fc.quote()
        if quote and quote not in text and reported & set(result.evidence_ids):
            component = self.state.locations.get("first_failing_component")
            end = "" if quote.endswith((".", "!", "?", "…")) else "."
            text = f"{text} {component} reported: “{quote}”{end}"
        return text

    def build_chain(self) -> list[Claim]:
        state, fc = self.state, self.fc
        lateness = [d.derivation_id for d in self.book.derivations.values() if d.kind == "lateness"]
        if lateness and state.lateness.get("late"):
            self.add(
                "observed",
                state.alerting_asset,
                f"delivery is {state.lateness.get('minutes_past_deadline')} minutes past deadline",
                ClaimKind.computed,
                [*lateness, *state.locations.get("trigger_evidence_ids", [])],
                on_chain=True,
            )
        failing = fc.failing_run()
        component = state.locations.get("first_failing_component")
        if failing is not None and component:
            tried = attempts_for(self.book, component, state.target_batch)
            against, backing = disputing(tried, failing), []
            if against:
                backing = [e for a in tried if a.state == "conflict" for e in corroborating(self.book, a)]
            self.add(
                "failed",
                component,
                f"failed for batch {failing.values.get('batch')}",
                ClaimKind.observed,
                [failing.evidence_id, *(e.evidence_id for e in backing)],
                conflicting_ids=against,
                on_chain=True,
                cause_time=None,
            )
        expected = self.leading.expected_observations if self.leading else []
        messages: list[str] = []
        if self.leading:
            seen = [
                f
                for f in self.leading.corroborating_observations
                if (r := self.result(f)) and r.holds is True and not self.told_by(SAYS_MORE.get(f))
            ]
            messages = [f for f in seen if f in SYMPTOM_FACTS]
            expected = [
                *(f for f in seen if f not in messages),
                *expected,
                *messages,
                *self.leading.trigger_observations,
            ]
        telling = [f for f in expected if f in MECHANISM_FACTS]
        mechanism_fact = next((f for f in telling if f in INPUT_FACTS), telling[0] if telling else None)
        for fact_id in expected:
            result = self.result(fact_id)
            if (
                fact_id == mechanism_fact
                or result is None
                or result.holds is not True
                or not result.evidence_ids
            ):
                continue
            if self.is_change(fact_id, result) or (
                fact_id == "task_failed_for_batch" and failing is not None
            ):
                continue
            self.add(
                "observed",
                component,
                result.says or FACTS[fact_id].description,
                ClaimKind.observed,
                result.evidence_ids,
                on_chain=True,
                mechanism_fact=fact_id,
                revision=self.revision_for(result.evidence_ids),
            )
        if mechanism_fact:
            result = self.result(mechanism_fact)
            if result is not None and result.holds is True and result.evidence_ids:
                told = [*messages, *(f for f in expected if f in REPORTED and f not in messages)]
                said = [i for f in told if (r := self.result(f)) and r.holds is True for i in r.evidence_ids]
                cited = list(dict.fromkeys([*result.evidence_ids, *said]))
                self.add(
                    "caused",
                    self.in_words(mechanism_fact, replace(result, evidence_ids=cited)),
                    self.effect_text(component, failing is not None),
                    ClaimKind.inferred,
                    cited,
                    on_chain=True,
                    mechanism_fact=mechanism_fact,
                    cause_time=self.mechanism_time(result),
                    effect_time=self.fc.failed_by() or self.failure_time,
                    revision=self.revision_for(result.evidence_ids),
                )
        for fact_id in expected:
            result = self.result(fact_id)
            if result is not None and result.holds is True and self.is_change(fact_id, result):
                records = [e for i in result.evidence_ids if (e := self.book.items.get(i))]
                changes = [e for e in records if e.source_type == "deployment_event"] or records
                times = [e.event_time for e in changes if e.event_time]
                self.add(
                    "initiated",
                    "the change before the failure",
                    FACTS[fact_id].description,
                    ClaimKind.inferred,
                    result.evidence_ids,
                    on_chain=True,
                    mechanism_fact=fact_id,
                    cause_time=min(times) if times else None,
                    effect_time=self.failure_time,
                )
                if result.detail.get("clock_disagreement"):
                    claim = self.claims[-1]
                    batch = self.book.items[result.detail["ordered_by"]]
                    self.claims[-1] = claim.model_copy(
                        update={
                            "cause_time": batch.event_time,
                            "conflicting_ids": [result.evidence_ids[0]],
                            "statement": f"{describe_change(changes[0].values)}."
                            " The failing batch already carries that revision, but the deployment record's"
                            " time is later than the failure, so the recorded clocks disagree.",
                        }
                    )
        return self.claims

    def effect_text(self, component: str | None, failed: bool) -> str:
        if failed:
            return f"failure of {component}"
        if self.state.signal_kind == "stalled_run":
            handle = self.book.handle_by_name(component) if component else None
            waits = handle is not None and handle.resource_type == "table"
            return f"missing run of {self.state.alerting_asset if waits else component}"
        if self.fc.service_failure() is not None:
            return f"errors of {component}"
        return f"abnormal values in {self.state.alerting_asset}"

    def is_change(self, fact_id: str, result: FactResult) -> bool:
        return fact_id in CHANGE_FACTS and any(
            (e := self.book.items.get(i)) is not None and e.source_type == "deployment_event"
            for i in result.evidence_ids
        )

    def mechanism_time(self, result: FactResult) -> datetime | None:
        if since := result.detail.get("since"):
            return parse_ts(str(since))
        if calls := result.detail.get("calls"):
            return max(parse_ts(c["time"]) for c in calls)
        run, service = self.fc.failing_run(), self.fc.service_failure()
        said = [e for e, _ in self.fc.error_sources()]
        own = {e.evidence_id for e in (run, service, *self.fc.failing_jobs(), *said) if e is not None}
        records = [
            e
            for i in result.evidence_ids
            if i not in own and (e := self.book.items.get(i)) and not self.measures_batch(e)
        ]
        times = [
            (in_force_since(self.fc, e)[0] or e.event_time)
            if e.source_type == "schema_snapshot"
            else e.event_time
            for e in records
        ]
        return max((t for t in times if t), default=None)

    def measures_batch(self, record: Evidence) -> bool:
        batch, target = record.values.get("batch"), self.fc.target_batch()
        if record.source_type != "metric_sample" or not batch or target is None:
            return False
        return parse_ts(str(batch)) <= target

    def revision_for(self, ids: list[str]) -> str | None:
        revisions = {
            e.revision
            for i in ids
            if (e := self.book.items.get(i)) and e.source_type == "repo_file" and e.revision
        }
        return next(iter(revisions)) if len(revisions) == 1 else None


async def read_owners(ctx: RunContext, state: WorkflowState, root: str) -> None:
    roles = fact_context(ctx, state).roles
    named = [ctx.book.handle_by_name(root), roles.get("input_table"), roles.get("producer")]
    handles = {h.handle: h for h in named if h is not None and h.resource_type in ASSET_TYPES}
    await ctx.read_many(
        [
            {"capability": "asset.get", "handle": h, "question": f"Who owns {h.display_name}?"}
            for h in handles.values()
        ]
    )


async def read_users(ctx: RunContext, state: WorkflowState, root: str) -> None:
    pipeline = fact_context(ctx, state).roles.get("failing_pipeline")
    if pipeline is None or pipeline.display_name == root:
        return
    shared = [
        e
        for e in ctx.book.of_type("deployment_event")
        if e.values.get("target") == pipeline.display_name and change_kind(e.values) != "code"
    ]
    if not shared:
        return
    asked = {"capability": "runs.list", "handle": pipeline}
    await ctx.read_many([{**asked, "question": f"Which steps run in {pipeline.display_name}?"}])
    steps = {str(r.values.get("task")) for r in ctx.book.where("task_run", pipeline=pipeline.display_name)}
    known = {str(e["from"]) for e in state.edges}
    handles = [h for n in sorted(steps - known - {root}) if (h := ctx.book.handle_by_name(n))]
    await ctx.read_many(
        [
            {"capability": "lineage.list", "handle": h, "question": f"What consumes {h.display_name}?"}
            for h in handles[:MOST_USERS]
        ]
    )
    merge_lineage(ctx.book, state)
    readers = {str(e["to"]) for e in state.edges if str(e["from"]) in steps - {root}}
    consumers = [h for n in sorted(readers) if (h := ctx.book.handle_by_name(n))]
    await ctx.read_many(
        [
            {"capability": "asset.get", "handle": h, "question": f"How critical is {h.display_name}?"}
            for h in consumers[:MOST_USERS]
            if h.resource_type in IMPACT_TYPES
        ]
    )


async def trace_downstream(ctx: RunContext, state: WorkflowState, root: str) -> None:
    seen: set[str] = set()
    for _ in range(3):
        graph = build_graph(
            [(e["from"], e["to"], e["verification"]) for e in state.edges if e["verification"] == "verified"]
        )
        reached = sorted(({root} | set(downstream(graph, root).reached)) - seen) if root in graph else [root]
        handles = [h for n in reached if (h := ctx.book.handle_by_name(n))]
        if not handles:
            break
        seen.update(reached)
        await ctx.read_many(
            [
                {"capability": "lineage.list", "handle": h, "question": f"What consumes {h.display_name}?"}
                for h in handles
            ]
        )
        merge_lineage(ctx.book, state)
    graph = build_graph(
        [(e["from"], e["to"], e["verification"]) for e in state.edges if e["verification"] == "verified"]
    )
    names = sorted(downstream(graph, root).reached) if root in graph else []
    handles = [h for n in names if (h := ctx.book.handle_by_name(n)) and h.resource_type in IMPACT_TYPES]
    await ctx.read_many(
        [
            {"capability": "asset.get", "handle": h, "question": f"How critical is {h.display_name}?"}
            for h in handles
        ]
    )


def classify_impact(ctx: RunContext, state: WorkflowState, root: str) -> list[ImpactItem]:
    graph = build_graph(
        [(e["from"], e["to"], e["verification"]) for e in state.edges if e["verification"] == "verified"]
    )
    names = sorted(downstream(graph, root).reached) if root in graph else []
    lateness_ids = [d.derivation_id for d in ctx.book.derivations.values() if d.kind == "lateness"]
    items: list[ImpactItem] = []
    for name in names:
        catalog = [e for e in ctx.book.of_type("asset_catalog") if e.values.get("name") == name]
        handle = ctx.book.handle_by_name(name)
        asset_type = (
            str(catalog[-1].values.get("type")) if catalog else handle.resource_type if handle else "unknown"
        )
        if asset_type not in IMPACT_TYPES:
            continue
        criticality = criticality_of(catalog[-1].values.get("criticality")) if catalog else "unknown"
        consumers = [e for e in ctx.book.of_type("consumer_schedule") if e.values.get("asset") == name]
        evidence = [c.evidence_id for c in catalog] + [c.evidence_id for c in consumers]
        if name == state.alerting_asset and state.lateness.get("late"):
            items.append(
                ImpactItem(
                    asset=name,
                    asset_type=asset_type,
                    status="confirmed_affected",
                    reason="delivery is past its deadline",
                    evidence_ids=unique(
                        evidence + lateness_ids + state.locations.get("trigger_evidence_ids", [])
                    ),
                    criticality=criticality,
                )
            )
            continue
        latest = (
            max(consumers, key=lambda c: at.timestamp() if (at := consumed_at(c.values)) else float("-inf"))
            if consumers
            else None
        )
        since = state.target_batch
        prior = earlier_failure(latest.values, since) if latest is not None else None
        if latest is not None and confirms(latest.values, since):
            items.append(
                ImpactItem(
                    asset=name,
                    asset_type=asset_type,
                    status="confirmed_affected",
                    reason=f"last consumption was {latest.values['last_run_status']} at {latest.values['last_run_at']}, after the affected batch",
                    evidence_ids=unique(evidence),
                    criticality=criticality,
                )
            )
        elif (
            latest is not None
            and latest.values.get("next_due")
            and parse_ts(latest.values["next_due"]) > ctx.data_cutoff
        ):
            items.append(
                ImpactItem(
                    asset=name,
                    asset_type=asset_type,
                    status="at_risk",
                    reason=f"next scheduled run at {latest.values['next_due']} will read data downstream of the failure"
                    + (f"; {prior}" if prior else ""),
                    evidence_ids=unique(evidence),
                    criticality=criticality,
                )
            )
        elif name in state.healthy_nodes:
            items.append(
                ImpactItem(
                    asset=name,
                    asset_type=asset_type,
                    status="healthy",
                    reason="proven healthy for the affected batch",
                    evidence_ids=unique(evidence),
                    criticality=criticality,
                )
            )
        else:
            items.append(
                ImpactItem(
                    asset=name,
                    asset_type=asset_type,
                    status="at_risk",
                    reason="reachable downstream of the failing component; no consumption evidence"
                    + (f"; {prior}" if prior else ""),
                    evidence_ids=unique(evidence),
                    criticality=criticality,
                )
            )
    return items


def impact_claims(builder: ClaimBuilder, state: WorkflowState) -> None:
    for item in state.impact:
        if item.status == "healthy" or not item.evidence_ids:
            continue
        relation = "affected" if item.status == "confirmed_affected" else "at_risk"
        builder.add(relation, item.asset, item.reason, ClaimKind.inferred, item.evidence_ids)


def severity_context(state: WorkflowState) -> dict[str, object]:
    affected = [i for i in state.impact if i.status == "confirmed_affected"]
    at_risk = [i for i in state.impact if i.status == "at_risk"]
    business = [
        f"{i.criticality} {i.asset_type} {i.asset} {i.status.replace('_', ' ')}"
        for i in [*affected, *at_risk]
    ]
    if state.lateness.get("late"):
        breach = f"delivery deadline missed by {state.lateness.get('minutes_past_deadline'):.0f} min ({state.lateness.get('derivation_id')})"
    elif at_risk:
        breach = f"no deadline missed yet; {len(at_risk)} downstream deadline(s) at risk"
    else:
        breach = "no SLA breach is verified from the evidence read"
    reached = {e["to"] for e in state.edges if e["verification"] == "verified"}
    spread = f"{len(affected)} consumer(s) confirmed affected, {len(at_risk)} at risk, {len(reached)} verified downstream edge target(s) known"
    return {
        "business_impact": business or ["no business consumer is shown to be affected"],
        "sla_breach": breach,
        "downstream_spread": spread,
        "signal": state.signal_kind,
    }


def severity_for(state: WorkflowState, book: EvidenceBook) -> None:
    incorrect = state.signal_kind == "metric_anomaly"
    assets = [
        ImpactAsset(
            i.asset,
            i.criticality,
            i.status == "confirmed_affected",
            missed_deadline=i.asset == state.alerting_asset and bool(state.lateness.get("late")),
            incorrect_data=incorrect and i.status == "confirmed_affected",
            deadline_pending=i.status == "at_risk",
            evidence_ids=tuple(i.evidence_ids),
        )
        for i in state.impact
        if i.status != "healthy"
    ]
    confirmed = state.verdict is not None and state.verdict.needs_diagnosis
    factors = severity_factors(state, book) if confirmed else []
    result = assess_severity(
        state.verdict is Verdict.false_alarm,
        assets,
        None,
        state.alerting_criticality,
        stated_severity(state.stated_severity) if state.verdict is not Verdict.inconclusive else None,
        factors,
        state.verdict is Verdict.recovered,
    )
    state.severity = {
        "level": result.level.value,
        "rule": result.rule,
        "provisional": result.provisional,
        "factors": [asdict(f) for f in factors],
        "elements": result.elements,
        "missing": result.missing_policy_data,
        "basis": severity_context(state),
    }


def in_place(fc: FactContext, leading: Hypothesis | None) -> bool:
    if fc.reader_code() is None or role_values(fc).get("failure_line"):
        return True
    if leading is None:
        return False
    if leading.failure_class in LIES_IN_CODE:
        agreed = leading.failure_class != "schema_contract" or bool(fc.book.of_type("data_contract"))
        return agreed and reader_line(fc) is not None
    seen = [*leading.expected_observations, *leading.corroborating_observations]
    return not any(f in SECOND_HAND_FACTS and (r := fc.results.get(f)) and r.holds for f in seen)


def note_open_rival(state: WorkflowState, leading: Hypothesis | None = None) -> None:
    lead = leading.hypothesis_id if leading else None
    rival = strongest_rival([h for h in state.hypotheses if h.hypothesis_id != lead])
    if rival is None or (rival.status is HypothesisStatus.rejected and rival.evidence_against):
        return
    what = (rival.description or rival.mechanism.replace("_", " ")).rstrip(".")
    reason = (rival.closure_reason or "not yet tested").rstrip(".")
    if rival.relation == "independent":
        question = f"Which part of the failure does the other cause explain ({rival.hypothesis_id})? {what}. It is {reason}."
        issue = {
            "text": f"A second cause is supported as well ({rival.hypothesis_id}): {what}. Correcting the first cause alone may not be enough.",
            "evidence_ids": rival.evidence_for,
        }
        if issue not in state.separate_issues:
            state.separate_issues.append(issue)
    elif rival.relation == "refined":
        question = f"A less specific reading also fits ({rival.hypothesis_id}): {what}. It is {reason}."
    elif rival.defining_observed or rival.evidence_for:
        question = f"Could another cause fit ({rival.hypothesis_id})? {what}. It stays {rival.status.value}: {reason}."
    else:
        question = f"Not tested ({rival.hypothesis_id}): {what}. No record that was read bears on it."
    if question not in state.open_questions:
        state.open_questions.append(question)


def suspected_text(
    state: WorkflowState, fc: FactContext, leading: Hypothesis | None, claims: list[Claim]
) -> str | None:
    if leading is None:
        return None
    initiated = next((c.statement for c in claims if c.relation == "initiated"), None)
    found = next(
        (
            r.says
            for f in sorted(leading.expected_observations, key=lambda f: f not in INPUT_FACTS)
            if (r := fc.results.get(f)) and r.holds and r.says
        ),
        None,
    )

    held = [
        FACTS[f].description for f in leading.expected_observations if (r := fc.results.get(f)) and r.holds
    ]
    described = leading.description if leading.source != "planner" else " ".join(held)
    lead = initiated or found or described
    component, quote = state.locations.get("first_failing_component"), fc.quote()
    if not component or not quote or quote in lead:
        return lead
    return f"{lead} {component} reported: “{quote}”{'' if quote.endswith(('.', '…')) else '.'}"


def state_behind(fc: FactContext, component: str) -> str | None:
    quote = fc.quote()
    if not quote:
        return None
    return (
        f"The state and history of {component} that its error is about (“{quote}”), for the failing run and the last"
        " good one: no permitted read returns it, so the owner of the component has to supply it"
    )


def ruled_out(hypotheses: list[Hypothesis]) -> list[str]:
    classes: dict[str, list[bool]] = {}
    for h in hypotheses:
        if h.source not in {"generic", "planner"}:
            rejected = h.status is HypothesisStatus.rejected and bool(h.evidence_against)
            classes.setdefault(h.failure_class, []).append(rejected)
    return sorted(name for name, states in classes.items() if all(states))


def note_single_origin(ctx: RunContext, state: WorkflowState, grade: Grade, claims: list[Claim]) -> None:
    cited = sorted({i for c in claims if c.on_chain for i in c.supporting_ids})
    if grade is Grade.high or not cited or independent_origins(cited, ctx.book) != 1:
        return
    question = (
        f"Does a second source confirm this? Everything that supports it ({', '.join(cited)}) comes from one."
    )
    if question not in state.open_questions:
        state.open_questions.append(question)


def note_candidates(state: WorkflowState, fc: FactContext) -> None:
    for candidate in reversed(candidate_changes(fc)):
        question = (
            f"Did this change cause the failure? {describe_change(candidate.record.values)}"
            f" ({candidate.record.evidence_id}). It fits because {candidate.reason}; it is not confirmed because"
            f" {candidate.doubt}."
        )
        if question not in state.open_questions:
            state.open_questions.append(question)


RELATIONS = frozenset(
    {"observed", "failed", "caused", "initiated", "preceded", "affected", "at_risk", "supported_by"}
)


def known_relation(claim: Claim) -> str:
    return claim.relation if claim.relation in RELATIONS else "other"


def told_checks(claim: Claim) -> dict[str, str]:
    if claim.origin != "model":
        return claim.validator_results
    return {name: result.partition(":")[0] for name, result in claim.validator_results.items()}


def record_diagnostician(state: WorkflowState, kept: list[Claim], rejected: list[Claim]) -> None:
    role = next((r for r in state.ai_roles if r.role == "diagnostician" and r.status == "used"), None)
    if role is None:
        return
    role.accepted = sum(c.origin == "model" for c in kept)
    role.rejected = sum(c.origin == "model" for c in rejected)
    role.details["rejected_claims"] = [
        {"relation": known_relation(c), "checks": told_checks(c)} for c in rejected if c.origin == "model"
    ][:6]
    if role.accepted == 0 and role.rejected:
        role.status = "rejected"
    model_kept = [c for c in kept if c.origin == "model"]
    role.decision = RoleDecision(
        result_ids=sorted({i for c in model_kept for i in c.supporting_ids}),
        accepted=[c.claim_id for c in model_kept],
        rejected=[
            {
                "claim": c.claim_id,
                "relation": known_relation(c),
                "cites": ", ".join(i for i in c.supporting_ids if SYSTEM_ID.fullmatch(i)),
                "reason": ", ".join(k for k, v in c.validator_results.items() if v.startswith("fail")),
            }
            for c in rejected
            if c.origin == "model"
        ][:6],
        reason="each claim must cite evidence and pass every validator check",
        effect=f"added {len(model_kept)} validated claims" if model_kept else "no claim was added",
        attempts=role.decision.attempts,
    )


@dataclass(frozen=True)
class GradeProposal:
    grade: Grade
    doubt: str
    evidence_ids: list[str]
    questions: list[str]
    refused: str = ""

    @property
    def reasoned(self) -> bool:
        return not self.refused


def doubt_refused(ctx: RunContext, state: WorkflowState, doubt: str, cited: list[str]) -> str:
    if not doubt or not cited:
        return "it named no weakness and record"
    names = " ".join(h.display_name for h in ctx.book.handles.values())
    problem = unsupported(doubt, f"{' '.join(source_text(ctx.book, i) or '' for i in cited)} {names}")
    if problem:
        return f"its doubt is not grounded: {problem}"
    denied = denies(doubt, state.claims, names_of(ctx.book, state.claims))
    return f"its doubt denies {denied}, which the records establish" if denied else ""


def asked(ctx: RunContext, state: WorkflowState, questions: list[str]) -> list[str]:
    everything = " ".join(source_text(ctx.book, i) or "" for i in [*ctx.book.items, *ctx.book.derivations])
    names = names_of(ctx.book, state.claims)
    known = f"{everything} {' '.join(names)} {' '.join(c.statement for c in state.claims)}"
    return [
        q
        for q in dict.fromkeys(" ".join(q.split()) for q in questions)
        if q.endswith("?")
        and len(sentences(q)) == 1
        and not FLAGGED.search(q)
        and unsupported(q, known) is None
        and denies(q, state.claims, names) is None
    ]


def weigh_proposal(ctx: RunContext, state: WorkflowState, proposal: GradeProposal) -> GradeProposal:
    kept = asked(ctx, state, proposal.questions)
    state.open_questions.extend(q for q in kept if q not in state.open_questions)
    role = next((r for r in state.ai_roles if r.role == "diagnostician"), None)
    if role is not None:
        role.details["open_questions"] = {"kept": len(kept), "dropped": len(proposal.questions) - len(kept)}
    return replace(proposal, refused=doubt_refused(ctx, state, proposal.doubt, proposal.evidence_ids))


def note_grade_proposal(state: WorkflowState, rule: Grade, final: Grade, proposal: GradeProposal) -> None:
    role = next(
        (r for r in state.ai_roles if r.role == "diagnostician" and r.status in {"used", "rejected"}), None
    )
    if role is None:
        return
    proposed = proposal.grade
    if proposed.rank < rule.rank and not proposal.reasoned:
        effect = f"its grade {proposed.value} was not used to lower {rule.value}: {proposal.refused}"
    elif proposed.rank > rule.rank:
        effect = (
            f"its grade {proposed.value} was not used: the model may only lower the rule grade {rule.value}"
        )
    elif final.rank < rule.rank:
        effect = f"its grade {proposed.value} lowered the rule grade {rule.value} to {final.value}"
    else:
        effect = f"its grade {proposed.value} matched the rule grade {rule.value}"
    role.summary = f"{role.accepted} model claims kept, {role.rejected} rejected by the validator; {effect}"
    role.decision.effect = f"{role.decision.effect}; {effect}"
    for attempt in role.decision.attempts:
        attempt.consequence = role.decision.effect


def evidence_for_model(ctx: RunContext, builder: ClaimBuilder) -> list[Evidence]:
    cited = [i for c in builder.claims for i in [*c.supporting_ids, *c.conflicting_ids]]
    if builder.leading:
        cited += [*builder.leading.evidence_for, *builder.leading.evidence_against]
    others = [
        e.evidence_id
        for kind in ("deployment_event", "provider_incident", "task_run", "service_log")
        for e in ctx.book.of_type(kind)
    ]
    chosen = [i for i in dict.fromkeys([*cited, *others, *ctx.book.items]) if i in ctx.book.items]
    return [ctx.book.items[i] for i in chosen[:MODEL_EVIDENCE]]


async def model_claims(
    ctx: RunContext, state: WorkflowState, deps: Deps, builder: ClaimBuilder
) -> GradeProposal | None:
    if not any(r.role == "planner" for r in state.ai_roles):
        left_to_rules(
            deps.model, ctx.settings.model.use, state, "planner", "not asked: the fixed checks were enough"
        )
    if left_to_rules(
        deps.model, ctx.settings.model.use, state, "diagnostician", "not asked: the rules stated the claims"
    ):
        return None
    payload = {
        "verdict": trusted(state.verdict.value) if state.verdict else None,
        "leading": {"id": builder.leading.hypothesis_id, "mechanism": trusted(builder.leading.mechanism)}
        if builder.leading
        else None,
        "claims": [
            {
                "id": c.claim_id,
                "relation": trusted(c.relation),
                "subject": c.subject,
                "object": c.object,
                "supporting_ids": c.supporting_ids,
            }
            for c in builder.claims
        ],
        "evidence": [
            {"id": e.evidence_id, "type": trusted(e.source_type), "excerpt": (e.excerpt or "")[:160]}
            for e in evidence_for_model(ctx, builder)
        ],
    }
    result = await call_structured(
        deps.model,
        deps.prompts,
        ctx.budget,
        ctx.trace,
        "diagnostician",
        payload,
        DiagnosticianOutput,
        "Which further claims does the evidence support?",
    )
    if result.value is None:
        model_fallback(state, "diagnostician", result, "claims and grade from rules only")
        return None
    for proposed in result.value.claims:
        builder.add(
            proposed.relation,
            proposed.subject,
            proposed.object,
            ClaimKind(proposed.kind),
            proposed.supporting_ids,
            conflicting_ids=proposed.conflicting_ids,
            quoted=proposed.quoted,
            origin="model",
        )
    state.ai_roles.append(
        AiRole(
            role="diagnostician",
            status="used",
            summary="",
            details={
                "proposed_claims": len(result.value.claims),
                "proposed_grade": result.value.proposed_grade,
            },
            decision=RoleDecision(attempts=[attempt_of("add_claims", result)]),
        )
    )
    cited = [i for i in result.value.doubt_evidence_ids if i in ctx.book.items or i in ctx.book.derivations]
    doubt = (result.value.doubt or "").strip()
    return GradeProposal(Grade(result.value.proposed_grade), doubt, cited, result.value.open_questions)


def note_limits(state: WorkflowState, fc: FactContext) -> None:
    if fc.failing_run() is None:
        return
    for note in fc.calls().notes():
        state.gap(note)
    for shot in undated_snapshots(fc):
        state.gap(
            f"the schema of {shot.values.get('table')} was captured at {iso(shot.event_time) if shot.event_time else 'an unknown time'},"
            f" after the failure ({shot.evidence_id}); no contract, batch or change record shows since when it was in"
            " force, so it is not used to explain the failure"
        )


def cap_grade(
    grade: CauseGrade, state: WorkflowState, fc: FactContext, claims: list[Claim], least: int
) -> None:
    if not state.signal_verified and grade.grade is Grade.high:
        grade.grade = Grade.medium
        grade.reasons.append("the alert itself could not be verified, so the grade is capped at Medium")
    if grade.grade is Grade.high and any(
        d.kind == "metric_anomaly" and d.result.get("flagged") and d.result.get("points", least) < least
        for d in fc.book.derivations.values()
    ):
        grade.grade = Grade.medium
        grade.reasons.append("the usual value rests on few measurements, so the grade is capped at Medium")
        grade.missing_checks.append(f"at least {least} earlier measurements of the value that changed")
    if grade.leading is not None and "commit_before_failure" in grade.leading.expected_observations:
        if grade.grade is Grade.high:
            grade.grade = Grade.medium
        grade.reasons.append(
            "a commit is recorded but not which revision ran, so the grade is at most Medium"
        )
        component = fc.state.locations.get("first_failing_component") or "the failing step"
        grade.missing_checks.append(f"the run record of {component} with the code revision it used")
    cited = {i for c in claims if c.on_chain for i in c.supporting_ids}
    if any((e := fc.book.items.get(i)) and e.values.get("time_basis") for i in cited):
        if grade.grade is Grade.high:
            grade.grade = Grade.medium
        grade.reasons.append(
            "two copies of a file show the change but not when it was made, so the grade is at most Medium"
        )
        grade.missing_checks.append("a record of when the change in that file was made")
    if (
        grade.grade is Grade.high
        and fc.service_failure() is not None
        and not any(c.relation == "initiated" and c.on_chain for c in claims)
    ):
        grade.grade = Grade.medium
        grade.reasons.append(
            "the service's own log proves the symptom, and no record shows what led to it, so the grade is at most Medium"
        )
    if state.locations.get("lineage_unverified") and grade.grade is Grade.high:
        grade.grade = Grade.medium
    if state.locations.get("lineage_unverified"):
        grade.reasons.append(
            "no recorded lineage connects the failing component to the alerting asset, so the grade is at most Medium"
        )


async def diagnose(ctx: RunContext, state: WorkflowState, deps: Deps) -> WorkflowState:
    ctx.trace.stage = "diagnose"
    ctx.trace.emit("stage_started", question="What is the cause, and what does it affect?")
    fc = fact_context(ctx, state)
    evaluate_all(fc)
    note_limits(state, fc)
    leading = pick_leading(state.hypotheses, fc.results)
    root = state.locations.get("first_failing_component")
    proposed: GradeProposal | None = None
    claims: list[Claim] = []
    if state.diagnosable() and root:
        builder = ClaimBuilder(ctx.book, state, fc, leading)
        builder.build_chain()
        await trace_downstream(ctx, state, root)
        await read_owners(ctx, state, root)
        await read_users(ctx, state, root)
        fc = fact_context(ctx, state)
        evaluate_all(fc)
        state.impact = classify_impact(ctx, state, root)
        impact_claims(builder, state)
        proposed = await model_claims(ctx, state, deps, builder)
        graph = build_graph(
            [(e["from"], e["to"], e["verification"]) for e in state.edges if e["verification"] == "verified"]
        )
        context = ValidationContext(
            ctx.book,
            fc.results,
            state.hypotheses,
            graph,
            root,
            state.open_questions,
            state.verdict,
            state.target_batch,
            leading.hypothesis_id if leading else None,
            frozenset(link.job.evidence_id for link in fc.warehouse_links() if link.status != "compatible"),
        )
        note_open_rival(state, leading)
        kept, rejected = validate_claims(builder.claims, context)
        for claim in rejected:
            ctx.trace.emit(
                "claim_rejected",
                detail={
                    "claim_id": claim.claim_id,
                    "relation": known_relation(claim),
                    "checks": told_checks(claim),
                },
            )
        claims = kept
        record_diagnostician(state, kept, rejected)
    state.claims = claims
    if proposed is not None:
        proposed = weigh_proposal(ctx, state, proposed)
    severity_for(state, ctx.book)
    located = in_place(fc, leading)
    usable = proposed.grade if proposed and proposed.reasoned else None
    grade = grade_cause(state.hypotheses, claims, fc.results, ctx.book, usable, located)
    if proposed is not None:
        rule = grade_cause(state.hypotheses, claims, fc.results, ctx.book, located=located).grade
        note_grade_proposal(state, rule, grade.grade, proposed)
        if grade.grade.rank < rule.rank:
            grade.reasons.append(
                f"the model lowered {rule.value} to {grade.grade.value} for a doubt of its own that is not"
                f" verified, citing {', '.join(proposed.evidence_ids)}: “{proposed.doubt}”"
            )
    if grade.leading is None and root and state.diagnosable() and (gap := state_behind(fc, root)):
        grade.missing_checks.insert(1, gap)
    least = ctx.settings.anomaly.min_points
    cap_grade(grade, state, fc, claims, least)
    by_rules = grade_cause(state.hypotheses, claims, fc.results, ctx.book, located=located)
    cap_grade(by_rules, state, fc, claims, least)
    state.cause = {
        "grade": grade.grade.value,
        "rule_grade": by_rules.grade.value,
        "reasons": grade.reasons,
        "hypothesis_id": grade.leading.hypothesis_id if grade.leading else None,
        "mechanism": grade.leading.mechanism if grade.leading else None,
        "failure_class": grade.leading.failure_class if grade.leading else None,
        "rival": grade.rival.hypothesis_id if grade.rival else None,
        "standing": grade.standing,
        "missing": grade.missing_checks,
        "trigger_gap": trigger_gap(grade.leading, fc.results, candidate_changes(fc)),
        "reported": fc.quote(),
        "suspected": suspected_text(state, fc, grade.leading, claims),
        "ruled_out": ruled_out(state.hypotheses),
    }

    unexplained = bool(state.diagnosable() and root)
    state.failure_class_final = (
        grade.leading.failure_class
        if grade.leading
        else "other"
        if unexplained
        else state.failure_class_provisional
    )
    note_candidates(state, fc)
    for link in fc.warehouse_links():
        if link.status != "compatible":
            question = (
                f"Provide the warehouse job record for the failing attempt. "
                f"Record {link.job.evidence_id} could not be linked because "
                f"{', '.join(link.reasons)}."
            )
            if question not in state.open_questions:
                state.open_questions.append(question)
                ctx.trace.emit(
                    "check_replayed",
                    question="Does the warehouse job match the failing attempt?",
                    evidence_ids=[link.job.evidence_id],
                    outcome=link.status,
                    detail={"reasons": list(link.reasons)},
                )
    note_single_origin(ctx, state, grade.grade, claims)
    match_history(ctx, state, fc)
    state.facts = {k: {"holds": v.holds, "evidence": v.evidence_ids} for k, v in fc.results.items()}
    for entry in state.loops:
        if entry.result == "pending":
            entry.result = f"Rechecked {len(claims)} claims. Confidence {grade.grade.value}. {len(grade.missing_checks)} missing checks."
    decide_loop(ctx, state, grade.grade, grade.missing_checks)
    ctx.trace.emit(
        "stage_completed",
        detail={"next": state.next_stage, "grade": grade.grade.value, "claims": len(claims)},
    )
    return state


def decide_loop(ctx: RunContext, state: WorkflowState, grade: Grade, missing: list[str]) -> None:
    state.next_stage = "recommend"
    if grade is Grade.high or not state.diagnosable() or not missing:
        state.stop_reason = "grade reached or no further evidence is obtainable"
        return
    unrun = [h for h in state.hypotheses if h.status is HypothesisStatus.open]
    limit = min(MAX_RETURNS, ctx.settings.budget.returns)
    if state.returns_used >= limit:
        state.stop_reason = f"return limit of {limit} reached"
    elif ctx.budget.in_reserve() or not ctx.budget.can_read():
        state.stop_reason = "budget exhausted"
    elif not unrun and not state.skipped_checks:
        state.stop_reason = "no permitted check remains for the missing evidence"
    else:
        state.returns_used += 1
        state.next_stage = "investigate"
        entry = LoopEntry(
            return_number=state.returns_used,
            unresolved_question=missing[0],
            read_requested="; ".join(state.skipped_checks[:2]) or "remaining open hypotheses",
            result="pending",
        )
        state.loops.append(entry)
        ctx.trace.emit("loop_return", detail={"return": state.returns_used, "question": missing[0]})
        return
    ctx.trace.emit("loop_return", detail={"stopped": True, "reason": state.stop_reason})
    state.loops.append(
        LoopEntry(
            return_number=state.returns_used,
            unresolved_question=missing[0],
            read_requested="none",
            result="stopped",
            stop_reason=state.stop_reason,
        )
    )

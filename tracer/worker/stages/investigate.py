import re
from datetime import timedelta
from typing import Any

from sqlalchemy import text

from tracer.common.timeutil import iso, parse_ts
from tracer.domain.cases import HandleView
from tracer.domain.evidence import TimeWindow
from tracer.domain.package import AiRole, RoleDecision, TimelineEntry
from tracer.domain.reasoning import Hypothesis, HypothesisStatus
from tracer.gateway.catalog import CAPABILITIES
from tracer.model.prompts import trusted
from tracer.model.schemas import PlannerOutput, ProposedCheck
from tracer.model.structured import attempt_of, call_structured, focused, left_to_rules, model_fallback
from tracer.playbooks.schema import Check
from tracer.worker.analysis.comparison import DIFF_KEYS, MATCH_KEYS, Comparison, TaskRun, select_comparison
from tracer.worker.analysis.facts import FACTS, FactContext, outage
from tracer.worker.analysis.history import PastIncident, rank
from tracer.worker.analysis.runs import attempts_for, failed_records, histories
from tracer.worker.analysis.timeline import Moment, build_timeline, eligible_initiating_changes
from tracer.worker.book import EvidenceBook
from tracer.worker.checks import CandidateCheck, check_reason, gather_candidates, rank_checks, resolve_check
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.hypotheses import evaluate, open_from_playbooks, shown_by
from tracer.worker.reconsider import follow_explanation, judge_second, known_facts, reconsider
from tracer.worker.roles import predecessors, resolve_roles, role_values
from tracer.worker.stages.common import merge_lineage
from tracer.worker.state import WorkflowState

ROUND_SIZE = 4
LONG_WINDOW = timedelta(days=45)
FIRST_ROUND_EXTRAS = 1
MOST_NAMED = 14
PLANNER_CHECKS = 12
ATTRIBUTES = (*MATCH_KEYS, *DIFF_KEYS)


def task_run_of(evidence: Any) -> TaskRun:
    values = evidence.values
    return TaskRun(
        evidence.evidence_id,
        str(values.get("run_id")),
        str(values.get("task")),
        parse_ts(values["batch"]),
        str(values.get("status")),
        {k: values[k] for k in ATTRIBUTES if k in values},
    )


def compare_runs(book: EvidenceBook, state: WorkflowState) -> Comparison | None:
    failing_name = state.locations.get("first_failing_component")
    if not failing_name or state.target_batch is None:
        return None
    runs = [e for e in book.of_type("task_run") if e.values.get("task") == failing_name]
    tried = attempts_for(book, failing_name, state.target_batch, backfill=True)
    failing = failed_records(tried)
    if not failing and (disputed := book.items.get(state.locations.get("disputed_failure") or "")):
        failing = [disputed]
    if not failing:
        return None
    settled = [a.record for h in histories(runs).values() for a in h if a.state != "conflict"]
    return select_comparison(task_run_of(failing[-1]), [task_run_of(r) for r in settled])


def select_comparable_run(ctx: RunContext, state: WorkflowState) -> None:
    result = compare_runs(ctx.book, state)
    if result is None:
        return
    inputs = [result.failing.evidence_id] + ([result.healthy.evidence_id] if result.healthy else [])
    if state.comparison.get("failing_evidence") == inputs[0] and state.comparison.get("healthy_evidence") == (
        inputs[1] if len(inputs) == 2 else None
    ):
        return
    derivation = ctx.derive(
        "comparable_run",
        inputs,
        "latest earlier success with matching project, environment, region, partition type and backfill flag",
        {"task": state.locations["first_failing_component"]},
        {
            "healthy": result.healthy.evidence_id if result.healthy else None,
            "differences": result.differences,
            "note": result.note,
        },
    )
    state.comparison = {
        "healthy_evidence": result.healthy.evidence_id if result.healthy else None,
        "failing_evidence": result.failing.evidence_id,
        "derivation": derivation.derivation_id,
        "note": result.note,
    }
    state.observed_differences = result.differences
    if result.healthy is None:
        state.gap(result.note)


def change_label(values: dict[str, Any]) -> str:
    kind, target = values.get("kind") or "unlabelled", values.get("target") or "an unnamed target"
    if values.get("revision"):
        return f"{kind} deployment {values['revision']} of {target}"
    if values.get("setting"):
        return f"{kind} change of {values['setting']} on {target}"
    if values.get("permission"):
        return f"{kind} change of {values['permission']} for {values.get('identity') or target}"
    return f"{kind} change of {target}"


def schema_difference(before: dict[str, Any], after: dict[str, Any]) -> str | None:
    old = {c["name"]: c for c in before.get("columns", [])}
    new = {c["name"]: c for c in after.get("columns", [])}
    if set(old) != set(new):
        return f"removed {sorted(set(old) - set(new))}, added {sorted(set(new) - set(old))}"
    changed = [
        f"{name} {key} {old[name].get(key)} to {new[name].get(key)}"
        for name in sorted(old)
        for key in ("type", "mode", "nullable")
        if old[name].get(key) is not None and old[name].get(key) != new[name].get(key)
    ]
    return ", ".join(changed) or None


def surrounding_moments(ctx: RunContext, state: WorkflowState) -> list[Moment]:
    found: list[Moment] = []
    healthy = ctx.book.items.get(state.comparison.get("healthy_evidence") or "")
    if healthy is not None and healthy.event_time:
        label = f"{healthy.values.get('task')} last succeeded, for batch {healthy.values.get('batch')}"
        found.append(Moment(healthy.event_time, label, "last_success", (healthy.evidence_id,)))
    for event in ctx.book.of_type("provider_incident"):
        if event.event_time:
            label = f"provider {outage(event.values)} began"
            found.append(Moment(event.event_time, label, "provider_incident", (event.evidence_id,)))
    for log in ctx.book.of_type("service_log"):
        status = log.values.get("status")
        if log.event_time and status is not None and int(status) >= 400:
            times = f", {log.values['count']} times" if int(log.values.get("count") or 1) > 1 else ""
            about = f" for the {log.values['batch']} batch" if log.values.get("batch") else ""
            label = f"{log.values.get('service')} answered with status {status}{times}{about}"
            found.append(Moment(log.event_time, label, "service_error", (log.evidence_id,)))
    grouped = {i for a in state.alerts if a.get("grouped", True) for i in a.get("evidence_ids", [])}
    for alert in ctx.book.of_type("alert"):
        if alert.event_time and alert.evidence_id in grouped:
            rule = alert.values.get("rule")
            named = f"alert {rule}" if rule and rule != "alert" else "alert"
            label = f"{named} on {(alert.values.get('resource') or {}).get('name')}"
            found.append(Moment(alert.event_time, label, "alert", (alert.evidence_id,)))
    return found


def build_state_timeline(ctx: RunContext, state: WorkflowState) -> None:
    moments: list[Moment] = []
    for e in ctx.book.of_type("deployment_event"):
        if not e.values.get("deployed_at"):
            continue
        moments.append(
            Moment(
                parse_ts(e.values["deployed_at"]),
                change_label(e.values),
                "deployment",
                (e.evidence_id,),
            )
        )
    for e in ctx.book.of_type("data_contract"):
        if not e.values.get("effective"):
            continue
        moments.append(
            Moment(
                parse_ts(e.values["effective"]),
                f"contract {e.values.get('version')} effective for {e.values.get('asset')}",
                "contract_change",
                (e.evidence_id,),
            )
        )
    snapshots = sorted(
        ctx.book.of_type("schema_snapshot"),
        key=lambda e: (str(e.values.get("table")), e.values["captured_at"]),
    )
    for before, after in zip(snapshots, snapshots[1:], strict=False):
        if before.values.get("table") != after.values.get("table"):
            continue
        if (label := schema_difference(before.values, after.values)) is not None:
            moments.append(
                Moment(
                    parse_ts(after.values["captured_at"]),
                    f"schema of {after.values.get('table')} changed: {label}",
                    "schema_change",
                    (before.evidence_id, after.evidence_id),
                )
            )
    failing = state.comparison.get("failing_evidence")
    failure_time = None
    if failing and failing in ctx.book.items:
        run = ctx.book.items[failing]
        failure_time = parse_ts(run.values.get("started_at") or run.values["batch"])
        moments.append(
            Moment(
                failure_time,
                f"{run.values.get('task')} "
                + ("started its failing run" if run.values.get("started_at") else "failed")
                + f" for batch {run.values['batch']}",
                "failure",
                (failing,),
            )
        )
    moments += surrounding_moments(ctx, state)
    items = build_timeline(moments, failure_time)
    state.timeline = [
        TimelineEntry(
            time=i.time,
            label=i.label,
            kind=i.kind,
            evidence_ids=list(i.evidence_ids),
            after_first_failure=i.after_first_failure,
        )
        for i in items
    ]
    eligible = eligible_initiating_changes(items, failure_time)
    state.locations["eligible_changes"] = [[i.label, list(i.evidence_ids)] for i in eligible]


async def read_own_log(ctx: RunContext, state: WorkflowState) -> None:
    fc = fact_context(ctx, state)
    run = fc.failing_run()
    if run is None or run.event_time is None or fc.reading().familiar:
        return
    unread = "The run record holds no error message."
    reason = "The error of the run matches no known symptom." if fc.error_sources() else unread
    start = run.event_time - timedelta(hours=1)
    window = TimeWindow(start=start, end=ctx.data_cutoff) if start < ctx.data_cutoff else None
    names = dict.fromkeys(str(run.values.get(k) or "") for k in ("task", "pipeline"))
    handles = [h for n in names if (h := ctx.book.handle_by_name(n))]
    await ctx.read_many(
        [
            {
                "capability": "logs.query",
                "handle": h,
                "question": f"What did {h.display_name} log when it failed?",
                "reason": reason,
                "window": window,
            }
            for h in handles
            if h.resource_type in CAPABILITIES["logs.query"].resource_types
        ]
    )


async def widen_run_history(ctx: RunContext, state: WorkflowState) -> None:
    failing = state.locations.get("first_failing_component")
    handle = ctx.book.handle_by_name(failing) if failing else None
    if state.comparison.get("healthy_evidence") or not state.comparison or handle is None:
        return
    if handle.resource_type != "task":
        return
    await ctx.read(
        "runs.list",
        handle,
        question=f"When did {failing} last succeed?",
        reason="No comparable success lies inside the usual window.",
        window=TimeWindow(start=ctx.data_cutoff - LONG_WINDOW, end=ctx.data_cutoff),
    )
    state.coverage_gaps = [g for g in state.coverage_gaps if g != state.comparison.get("note")]
    select_comparable_run(ctx, state)


async def read_surroundings(ctx: RunContext, state: WorkflowState) -> None:
    stream = ctx.book.handles.get(state.alert_stream or "")
    fc = fact_context(ctx, state)
    run, healthy = fc.failing_run(), fc.healthy_run()
    seen = state.locations.get("first_failing_time")
    at = run.event_time if run is not None else parse_ts(str(seen)) if seen else None
    if stream is None or at is None:
        return
    since = healthy.event_time if healthy is not None and healthy.event_time else at
    window = TimeWindow(start=since - timedelta(hours=24), end=min(at, ctx.data_cutoff))
    signs = fc.reading().signs
    wanted: list[tuple[str, str, TimeWindow | None]] = [
        ("deploy.get", "What else changed on the platform before the failure?", window)
    ]
    if signs & {"quota", "rate_limit", "throttled"}:
        wanted.append(("quota.get", "Which quota was used up when the run failed?", None))
    if signs & {"unavailable", "connection", "time_limit"} or run is None:
        wanted.append(("service_health.list", "Was a provider incident open when the run failed?", None))
    await ctx.read_many(
        [{"capability": c, "handle": stream, "question": q, "window": w, "limit": 20} for c, q, w in wanted]
    )


async def read_history(ctx: RunContext, state: WorkflowState) -> None:
    stream = ctx.book.handles.get(state.alert_stream or "")
    if stream is None or state.locations.get("first_failing_component") is None:
        return
    await ctx.read(
        "incidents.search",
        stream,
        question="Has a similar incident been closed before?",
        reason="A past incident can suggest what to check; it never counts as evidence of this cause.",
    )


def match_history(ctx: RunContext, state: WorkflowState, fc: FactContext) -> None:
    past = [
        PastIncident(
            str(e.values.get("incident_id")),
            str(e.values.get("summary") or ""),
            e.values.get("failure_class"),
            str(e.values["closed_at"]) if e.values.get("closed_at") else None,
            "incident history",
            e.evidence_id,
            (str(e.values.get("operation") or ""),),
        )
        for e in ctx.book.of_type("past_incident")
    ]
    names = {name: "component" for name in sorted(fc.workload())}
    for role, label in (("input_table", "input"), ("producer", "source")):
        if role in fc.roles:
            names.setdefault(fc.roles[role].display_name, label)
    if state.alerting_asset:
        names.setdefault(state.alerting_asset, "alerting asset")
    query = " or ".join(f'"{n}"' for n in names if '"' not in n)
    if query and state.project != "unknown" and state.environment != "unknown":
        with ctx.engine.connect() as connection:
            rows = connection.execute(
                text(
                    "select p.incident_id, p.closed_at, p.summary from past_incidents p"
                    " join incidents i on i.incident_id = p.incident_id"
                    " where p.incident_id <> :i and p.tsv @@ websearch_to_tsquery('english', :q)"
                    " and i.project_scope = :project and i.environment = :environment"
                    " order by p.closed_at desc limit 10"
                ),
                {
                    "i": state.incident_id,
                    "q": query,
                    "project": state.project,
                    "environment": state.environment,
                },
            ).all()
        past += [
            PastIncident(
                row[0],
                str(row[2].get("root_cause") or ""),
                row[2].get("failure_class"),
                iso(row[1]),
                "earlier review here; whether the repair worked is not recorded",
                None,
                (str(row[2].get("asset") or ""), str(row[2].get("component") or "")),
            )
            for row in rows
        ]
    state.history_hints = rank(past, names, state.failure_class_final, fc.error_text())


def routing_tags(ctx: RunContext, state: WorkflowState, fc: FactContext) -> set[str]:
    tags: set[str] = set()
    if fc.failing_run() is not None:
        tags.add("failed_task")
    if state.lateness:
        tags.add("alert_freshness")
    if any(t.kind == "schema_change" for t in state.timeline):
        tags.add("schema_change_observed")
    if fc.failing_jobs():
        tags.add("failed_query_after_successful_ingest")
    if any(a.get("rule") == "task_failed" and a.get("grouped") for a in state.alerts):
        tags.add("downstream_task_failed")
    if any(
        m.values.get("status") in {"late", "partial", "missing"} for m in ctx.book.of_type("batch_manifest")
    ):
        tags.add("late_partition")
    symptoms = {
        "permission_denied_error": "permission_error",
        "connection_failure_error": "connection_error",
        "resource_limit_error": "resource_limit",
        "stack_trace_in_error": "stack_trace",
        "value_rejected_error": "value_error",
        "null_violation_error": "value_error",
        "quota_limit_error": "quota_error",
        "location_mismatch_error": "cloud_error",
    }
    tags.update(tag for fact_id, tag in symptoms.items() if fc.other(fact_id).holds)
    if ctx.book.of_type("provider_incident"):
        tags.add("cloud_error")
    if ctx.book.of_type("quota_usage"):
        tags.add("quota_error")
    if any(
        d.kind in {"modified_z", "metric_anomaly"} and d.result.get("flagged")
        for d in ctx.book.derivations.values()
    ):
        tags.add("data_anomaly")
    if any(d.kind == "expected_run" and d.result.get("absent") for d in ctx.book.derivations.values()):
        tags.add("stalled_run")
    if fc.other("rate_limit_events_seen").holds:
        tags.add("rate_limit_events")
    if any(m.values.get("duplicate_keys") for m in ctx.book.of_type("batch_manifest")):
        tags.add("duplicate_keys")
    return tags


def fact_context(ctx: RunContext, state: WorkflowState) -> FactContext:
    roles = resolve_roles(state, ctx.book)
    state.roles = {k: v.display_name for k, v in roles.items()}
    return FactContext(ctx.book, state, roles)


def relevant_facts(state: WorkflowState, deps: Deps, fc: FactContext) -> list[str]:
    asked = {f for h in state.hypotheses for f in h.expected_observations + h.contradicting_observations}
    return sorted(f for f in FACTS if f in asked or fc.other(f).holds)


def suggestion(c: CandidateCheck, source: str, ranks: dict[str, int]) -> dict[str, Any]:
    return {
        "key": c.key,
        "check": f"{c.capability} on {c.handle.display_name}",
        "capability": c.capability,
        "resource": c.handle.display_name,
        "revision": c.known_revision,
        "parameters": dict(c.parameters),
        "source": source,
        "rule_rank": ranks.get(c.key),
        "outcome": "skipped",
        "reason": "",
        "evidence_ids": [],
    }


def bind_check(
    ctx: RunContext, named: ProposedCheck, permitted: dict[str, CandidateCheck]
) -> CandidateCheck | dict[str, Any] | None:

    def fits(c: CandidateCheck) -> bool:
        return (c.capability, c.handle.display_name) == (named.capability, named.resource)

    if named.key is not None:
        chosen = permitted.get(named.key)
        return chosen if chosen is not None and fits(chosen) else None
    if matching := [c for c in permitted.values() if fits(c)]:
        return matching[0]
    read = [
        e.evidence_id
        for e in ctx.book.items.values()
        if e.capability == named.capability and ctx.book.name_of(e) == named.resource
    ]
    if not read:
        return None
    return {
        "key": f"{named.capability}|{named.resource}",
        "check": f"{named.capability} on {named.resource}",
        "capability": named.capability,
        "resource": named.resource,
        "source": "mechanism",
        "outcome": "already_read",
        "reason": "it was read before the model was asked",
        "evidence_ids": read[:20],
    }


async def consult_planner(
    ctx: RunContext, state: WorkflowState, deps: Deps, fc: FactContext, ranked: list[CandidateCheck]
) -> list[CandidateCheck]:
    if state.rules_know() and left_to_rules(
        deps.model,
        ctx.settings.model.use,
        state,
        "planner",
        "not asked: the rules already had a supported explanation",
    ):
        return ranked
    permitted = {f"K{n}": c for n, c in enumerate(ranked[:PLANNER_CHECKS], 1)}
    standing = [h for h in state.hypotheses if h.status is not HypothesisStatus.rejected]
    payload = {
        "failing_component": state.locations.get("first_failing_component"),
        "error": fc.error_text()[:400],
        "hypotheses": {
            status: {h.hypothesis_id: trusted(h.mechanism) for h in standing if h.status.value == status}
            for status in sorted({h.status.value for h in standing})
        },
        "comparison": {
            "healthy_record": state.comparison.get("healthy_evidence"),
            "failing_record": state.comparison.get("failing_evidence"),
            "differences": state.observed_differences,
        },
        "checks": [
            {
                "key": trusted(key),
                "capability": trusted(c.capability),
                "resource": c.handle.display_name,
                "informs": trusted(
                    " ".join([h.hypothesis_id for h in standing if h.hypothesis_id in c.informs][:MOST_NAMED])
                ),
            }
            for key, c in list(permitted.items())[:PLANNER_CHECKS]
        ],
        "known_facts": [trusted(f) for f in relevant_facts(state, deps, fc)],
        "review_question": state.follow_up_question or "",
    }
    result = await call_structured(
        deps.model,
        deps.prompts,
        ctx.budget,
        ctx.trace,
        "planner",
        payload,
        PlannerOutput,
        "Which permitted check should run first, and which mechanisms are missing?",
    )
    if result.value is None:
        model_fallback(
            state,
            "planner",
            result,
            "checks ordered by rules: identity resolution, separation of hypotheses, cost, name",
        )
        return ranked
    plan = result.value
    shows = shown_by(deps.registry.every())
    unknown_keys = [k for k in plan.check_order if k not in permitted]
    order = list(dict.fromkeys(k for k in plan.check_order if k in permitted))
    chosen = {permitted[k].key for k in order}
    reordered = [permitted[k] for k in order] + [c for c in ranked if c.key not in chosen]
    known = {r.display_name for r in fc.roles.values()}
    capabilities = {c.capability for c in ranked}
    ranks = {c.key: n for n, c in enumerate(ranked, 1)}
    state.model_checks = [suggestion(permitted[k], "order", ranks) for k in order]
    accepted: list[str] = []
    refused: list[dict[str, str]] = []
    for position, planned in enumerate(plan.hypotheses[:2], 1):
        facts = [*planned.expected_observations, *planned.contradicting_observations]
        problem = (
            "no expected observation"
            if not planned.expected_observations
            else "unknown observation id"
            if any(f not in FACTS for f in facts)
            else "resource outside the investigation"
            if planned.check.resource not in known
            or (planned.component is not None and planned.component not in known)
            else "capability not permitted now"
            if planned.check.capability not in capabilities
            else "no permitted check reads that from this resource"
            if (bound := bind_check(ctx, planned.check, permitted)) is None
            else "unknown failure class"
            if planned.failure_class not in shows
            else "no observation of its own class: the place, the time or another class does not show it"
            if not set(planned.expected_observations) & shows[planned.failure_class]
            else None
        )
        if problem:
            proposal = f"model proposal {position}"
            refused.append({"proposal": proposal, "reason": problem})
            ctx.trace.emit(
                "hypothesis_updated",
                outcome="refused",
                detail={"rejected_planner_proposal": proposal, "reason": problem},
            )
            continue
        number = len(state.hypotheses) + 1
        state.hypotheses.append(
            Hypothesis(
                hypothesis_id=f"H{number}",
                failure_class=planned.failure_class,
                component=planned.component,
                mechanism=f"proposed_{number}",
                description=planned.description[:300],
                expected_observations=planned.expected_observations,
                contradicting_observations=planned.contradicting_observations,
                cheapest_discriminating_check=f"{planned.check.capability} on {planned.check.resource}",
                source="planner",
            )
        )
        accepted.append(f"H{number}")
        assert bound is not None
        if isinstance(bound, CandidateCheck):
            if all(s["key"] != bound.key for s in state.model_checks):
                state.model_checks.append(suggestion(bound, "mechanism", ranks))
        else:
            state.model_checks.append(bound)
        opened(ctx, state.hypotheses[-1:])
    moved = [c.key for c in reordered] != [c.key for c in ranked]
    named = [f"{c.capability} on {c.handle.display_name}" for c in ranked]
    chose = permitted[order[0]] if order else None
    if order:
        first = permitted[order[0]]
        state.model_check = {
            "key": first.key,
            "check": f"{first.capability} on {first.handle.display_name}",
            "rule_rank": next(i for i, c in enumerate(ranked, 1) if c.key == first.key),
            "executed": False,
            "evidence_ids": [],
        }
    state.ai_roles.append(
        AiRole(
            role="planner",
            status="used",
            summary=(
                f"ordered {len(order)} of {len(ranked)} permitted checks"
                + (", changing the order" if moved else ", keeping the rule order")
                + f"; {len(accepted)} proposed mechanisms kept open, {len(refused)} refused"
            ),
            accepted=len(order) + len(accepted),
            rejected=len(unknown_keys) + len(refused),
            decision=RoleDecision(
                checks=[f"{c.capability} on {c.handle.display_name}" for c in reordered][:8],
                accepted=accepted,
                rejected=refused,
                reason="only permitted checks and registered observations are kept",
                effect=("changed the order of permitted checks" if moved else "kept the rule order")
                + (f"; opened {', '.join(accepted)} as open hypotheses" if accepted else ""),
                attempts=[
                    attempt_of(
                        "order_checks",
                        result,
                        default_choice=named[0] if named else None,
                        model_choice=named[ranks[chose.key] - 1] if chose else None,
                        rule_rank=ranks[chose.key] if chose else None,
                        rejected=[
                            *(r["reason"] for r in refused),
                            *["unknown check key"] * len(unknown_keys),
                        ],
                        consequence="changed the order of permitted checks"
                        if moved
                        else "kept the rule order",
                    )
                ],
            ),
            details={
                "order": [f"{c.capability} on {c.handle.display_name}" for c in reordered][:8],
                "ignored_keys": len(unknown_keys),
                "proposed": accepted,
                "refused": refused,
            },
        )
    )
    return reordered


def opened(ctx: RunContext, hypotheses: list[Hypothesis]) -> None:
    for h in hypotheses:
        ctx.trace.emit(
            "hypothesis_opened",
            hypothesis_id=h.hypothesis_id,
            question=h.description or None,
            outcome=h.status.value,
            detail={"mechanism": h.mechanism, "failure_class": h.failure_class, "source": h.source},
        )


def update_hypotheses(
    ctx: RunContext, state: WorkflowState, fc: FactContext, remaining: dict[str, bool]
) -> None:
    fc.results.clear()
    before = {h.hypothesis_id: h for h in state.hypotheses}
    state.hypotheses = evaluate(state.hypotheses, fc, remaining)
    for h in state.hypotheses:
        old = before[h.hypothesis_id]
        if (old.status, old.closure_reason, old.evidence_for, old.evidence_against) == (
            h.status,
            h.closure_reason,
            h.evidence_for,
            h.evidence_against,
        ):
            continue
        ctx.trace.emit(
            "hypothesis_updated",
            hypothesis_id=h.hypothesis_id,
            status_change=f"{old.status.value} -> {h.status.value}",
            outcome=h.status.value,
            evidence_ids=list(dict.fromkeys([*h.evidence_for, *h.evidence_against]))[:20],
            detail={"reason": h.closure_reason, "mechanism": h.mechanism},
        )


BASELINE = (
    ("logs.query", "producer"),
    ("deploy.get", "producer"),
    ("contract.get", "input_table"),
    ("service_health.list", "producer"),
    ("quota.get", "producer"),
)


def baseline_checks(
    roles: dict[str, HandleView], values: dict[str, str], done: set[str]
) -> list[CandidateCheck]:
    found = [resolve_check(Check(capability=c, role=r), roles, values)[0] for c, r in BASELINE]
    return [c for c in found if c is not None and c.key not in done]


async def run_round(ctx: RunContext, state: WorkflowState, deps: Deps) -> bool:
    fc = fact_context(ctx, state)
    values = role_values(fc)
    playbooks = {p.id: p for p in (deps.registry.get(i) for i in state.active_playbooks)}
    done = set(state.checks_done)
    candidates, waiting = gather_candidates(playbooks, state.hypotheses, fc.roles, values, done)
    unavailable = {
        (item["capability"], item["resource"])
        for item in ctx.source_outcomes
        if item["outcome"] in {"unavailable", "unsupported", "denied", "timeout"}
    }
    ranked = rank_checks(candidates, state.hypotheses, unavailable)
    if state.follow_up_question:
        words = set(re.findall("[a-z]{4,}", state.follow_up_question.lower()))

        def relevance(candidate: CandidateCheck) -> int:
            terms = " ".join(
                [
                    candidate.role,
                    candidate.capability,
                    candidate.question,
                    *(h.mechanism for h in state.hypotheses if h.hypothesis_id in candidate.informs),
                ]
            )
            return len(words.intersection(re.findall("[a-z]{4,}", terms.lower())))

        ranked.sort(key=relevance, reverse=True)
    facts = known_facts(state, fc)
    second = None
    asked = any(r.role == "planner" for r in state.ai_roles)
    # Where every check will be read within two rounds, asking for an order costs time and changes nothing.
    order_matters = bool(state.checks_done) and len(ranked) > 2 * ROUND_SIZE
    if not asked and (order_matters or not focused(deps.model, ctx.settings.model.use)):
        ranked = await consult_planner(ctx, state, deps, fc, ranked)
    elif asked and (second := await reconsider(ctx, state, deps, facts, ranked)) is not None:
        if (known := next((s for s in state.model_checks if s["key"] == second.key), None)) is None:
            ranks = {c.key: n for n, c in enumerate(ranked, 1)}
            state.model_checks.append(known := suggestion(second, "order", ranks))
        known["outcome"] = "skipped"
    follow_explanation(state, facts, set(ctx.book.items))
    wanted = {s["key"]: n for n, s in enumerate(state.model_checks, 1) if s["outcome"] == "skipped"}
    if second is not None:
        wanted[second.key] = 0
    ranked.sort(key=lambda c: wanted.get(c.key, len(state.model_checks) + 1))
    baseline = baseline_checks(fc.roles, values, done) if not state.checks_done else []
    keys = {c.key for c in baseline}
    chosen: list[CandidateCheck] = (
        baseline + [c for c in ranked if c.key not in keys][: FIRST_ROUND_EXTRAS if baseline else ROUND_SIZE]
    )
    state.skipped_checks = [
        f"{c.capability} on {c.handle.display_name}" for c in ranked if c.key not in {x.key for x in chosen}
    ]
    state.pending_checks = [{"note": w} for w in waiting]
    if not chosen:
        return False
    pending: dict[str, dict[str, Any]] = {
        c.key: {
            "capability": c.capability,
            "handle": c.handle,
            "question": c.question,
            "known_revision": c.known_revision,
            "parameters": dict(c.parameters) or None,
            "hypothesis_id": sorted(c.informs)[0] if c.informs else None,
            "reason": (
                "baseline evidence for comparing the failing and healthy execution"
                if c.key in keys
                else check_reason(c, state.hypotheses, unavailable)
            ),
        }
        for c in chosen
    }
    for picked in [s for s in state.model_checks if s["outcome"] == "skipped" and s["key"] in pending]:
        request: dict[str, Any] = pending.pop(picked["key"])
        request["reason"] = "selected by the planner among the permitted checks"
        result = await ctx.read(**request)
        returned = [r.evidence_id for r in result.records]
        said = result.skipped_reason or (
            str(result.response.source_status.outcome) if result.response else "not read"
        )
        picked["evidence_ids"] = returned
        picked["outcome"] = "returned" if returned else "executed" if result.response else "skipped"
        picked["reason"] = said
        if state.model_check and state.model_check["key"] == picked["key"]:
            state.model_check.update(
                executed=result.response is not None, evidence_ids=returned, outcome=said
            )
    await ctx.read_many(list(pending.values()))
    state.checks_done.extend(c.key for c in chosen)
    return True


async def find_producer(ctx: RunContext, state: WorkflowState, hops: int = 3) -> None:
    roles = fact_context(ctx, state).roles
    table = roles.get("input_table")
    if table is None or "producer" in roles:
        return
    seen, frontier = {table.display_name}, [table.display_name]
    for _ in range(hops):
        handles = [h for n in frontier if (h := ctx.book.handle_by_name(n)) and h.resource_type != "service"]
        if not handles or not ctx.budget.can_read():
            return
        await ctx.read_many(
            [
                {"capability": "lineage.list", "handle": h, "question": f"What produces {h.display_name}?"}
                for h in handles
            ]
        )
        merge_lineage(ctx.book, state)
        names = {h.display_name for h in handles}
        frontier = sorted(
            {e["from"] for e in state.edges if e["to"] in names and e["verification"] == "verified"} - seen
        )
        seen.update(frontier)
        if any((h := ctx.book.handle_by_name(n)) and h.resource_type == "service" for n in frontier):
            return


async def survey_inputs(ctx: RunContext, state: WorkflowState, most: int = 6) -> None:
    failing = state.locations.get("first_failing_component")
    tables = [
        h
        for name in (predecessors(state, failing) if failing else [])
        if (h := ctx.book.handle_by_name(name)) and h.resource_type == "table"
    ]
    if len(tables) < 2:
        return
    if len(tables) > most:
        state.gap(f"only {most} of {len(tables)} inputs of {failing} were compared")
    await ctx.read_many(
        [
            {
                "capability": capability,
                "handle": handle,
                "question": f"Is {handle.display_name} the input that differs from the healthy run?",
            }
            for handle in tables[:most]
            for capability in ("data.profile.get", "warehouse.schema.get")
        ]
    )


async def investigate(ctx: RunContext, state: WorkflowState, deps: Deps) -> WorkflowState:
    ctx.trace.stage = "investigate"
    ctx.trace.emit(
        "stage_started",
        question="Which mechanism explains the failure?",
        detail={"follow_up_question": state.follow_up_question} if state.follow_up_question else None,
    )
    first_pass = not state.hypotheses
    if first_pass:
        select_comparable_run(ctx, state)
        await widen_run_history(ctx, state)
        await read_own_log(ctx, state)
        build_state_timeline(ctx, state)
        await read_history(ctx, state)
        await read_surroundings(ctx, state)
        await survey_inputs(ctx, state)
        await find_producer(ctx, state)
        fc = fact_context(ctx, state)
        routed = deps.registry.route(routing_tags(ctx, state, fc))
        state.active_playbooks = [p.id for p in routed]
        state.hypotheses = open_from_playbooks(routed, [], state.locations.get("first_failing_component"))
        opened(ctx, state.hypotheses)
    known_evidence = set(ctx.book.items)
    progressed = await run_round(ctx, state, deps)
    if set(ctx.book.items) - known_evidence:
        select_comparable_run(ctx, state)
    build_state_timeline(ctx, state)
    fc = fact_context(ctx, state)
    late = [
        p for p in deps.registry.route(routing_tags(ctx, state, fc)) if p.id not in state.active_playbooks
    ]
    if late:
        state.active_playbooks += [p.id for p in late]
        added = open_from_playbooks(late, state.hypotheses, state.locations.get("first_failing_component"))
        state.hypotheses += added
        opened(ctx, added)
    remaining = {h.hypothesis_id: progressed for h in state.hypotheses}
    update_hypotheses(ctx, state, fc, remaining)
    judge_second(state, fc.results, ROUND_SIZE)
    state.facts = {k: {"holds": v.holds, "evidence": v.evidence_ids} for k, v in fc.results.items()}
    unsettled = [
        h
        for h in state.hypotheses
        if h.status in {HypothesisStatus.open, HypothesisStatus.unresolved}
        and h.source not in {"generic", "planner"}
    ]
    state.next_stage = (
        "investigate"
        if progressed and unsettled and not ctx.budget.in_reserve() and ctx.budget.can_read()
        else "diagnose"
    )
    ctx.trace.emit("stage_completed", detail={"next": state.next_stage, "checks_run": len(state.checks_done)})
    return state

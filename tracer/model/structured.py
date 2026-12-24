import time
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from tracer.domain.package import AiRole, RoleDecision
from tracer.model.client import DisabledModelClient, ModelClient, ModelTimeout, ModelUnavailable, dumps
from tracer.model.prompts import PromptLibrary, seal, unsealed, untrusted
from tracer.worker.budget import BudgetManager
from tracer.worker.state import WorkflowState
from tracer.worker.trace import TraceWriter

MIN_WAIT_S = 5.0
FALLBACK_STATUS: dict[str, Any] = {
    "disabled": "disabled",
    "unavailable": "unavailable",
    "timed_out": "timed_out",
    "invalid": "rejected",
    "budget": "skipped",
}
OUTPUT_RESERVE = {"planner": 1200, "diagnostician": 1400, "adviser": 1200, "narrator": 900, "repair": 1200}


@dataclass
class StructuredResult[T: BaseModel]:
    value: T | None
    reason: str | None = None
    outcome: Literal["ok", "disabled", "unavailable", "timed_out", "invalid", "budget"] = "ok"


async def call_structured[T: BaseModel](
    client: ModelClient,
    prompts: PromptLibrary,
    budget: BudgetManager,
    trace: TraceWriter,
    template_id: str,
    payload: dict[str, Any],
    output: type[T],
    question: str,
) -> StructuredResult[T]:
    if isinstance(client, DisabledModelClient):
        return StructuredResult(None, "the model is disabled by configuration", "disabled")
    prompt = prompts.get(template_id)
    schema = output.model_json_schema()
    user = prompt.render(payload=dumps(seal(payload)))
    reserve = OUTPUT_RESERVE[template_id]
    estimate = budget.estimate_tokens(prompt.system + user + dumps(schema))
    if not budget.can_call_model(estimate, reserve):
        trace.emit(
            "budget_limit",
            question=question,
            detail={"limit": budget.limits_hit[-1], "template": template_id},
        )
        return StructuredResult(None, budget.limits_hit[-1], "budget")
    previous_text = ""
    errors = ""
    until = budget.elapsed() + budget.role_wait(template_id)
    for attempt in range(2):
        if attempt == 1:
            repair = prompts.get("repair")
            user = repair.render(previous=untrusted(previous_text[:2000]), errors=errors[:1500])
            estimate = budget.estimate_tokens(prompt.system + user + dumps(schema))
            if not budget.can_call_model(estimate, reserve):
                trace.emit(
                    "budget_limit",
                    question=question,
                    detail={"limit": budget.limits_hit[-1], "template": "repair"},
                )
                return StructuredResult(None, "repair budget unavailable", "budget")
        wait = until - budget.elapsed()
        if wait < MIN_WAIT_S:
            budget.note(f"{template_id} wait limit reached: time kept for later roles")
            trace.emit(
                "budget_limit",
                question=question,
                detail={"limit": budget.limits_hit[-1], "template": template_id},
            )
            return StructuredResult(None, budget.limits_hit[-1], "budget")
        budget.begin_model()
        started = time.monotonic()
        try:
            result = await client.complete(prompt.system, user, schema, reserve, wait)
        except ModelUnavailable as error:
            seconds = time.monotonic() - started
            budget.record_failure(seconds, repair=attempt == 1)
            trace.emit(
                "model_call",
                question=question,
                outcome="failed",
                duration_ms=int(seconds * 1000),
                detail={
                    "template": template_id if attempt == 0 else "repair",
                    "prompt_sha256": prompt.sha256,
                    "attempt": attempt + 1,
                    "wait_s": round(wait, 1),
                    "reason": str(error)[:200],
                    "tokens": "not reported for a failed call",
                },
            )
            trace.emit(
                "degraded", question=question, detail={"reason": f"inference unavailable: {error}"[:200]}
            )
            if isinstance(error, ModelTimeout):
                return StructuredResult(None, str(error), "timed_out")
            return StructuredResult(None, "inference unavailable", "unavailable")
        budget.record_model(
            result.input_tokens, result.output_tokens, estimate, result.seconds, repair=attempt == 1
        )
        previous_text = result.text
        try:
            value = output.model_validate_json(unsealed(result.text))
        except ValidationError as error:
            errors = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors())
            trace.emit(
                "model_call",
                question=question,
                outcome="invalid_output",
                tokens={"input": result.input_tokens, "output": result.output_tokens},
                detail={
                    "template": template_id if attempt == 0 else "repair",
                    "prompt_sha256": prompt.sha256,
                    "attempt": attempt + 1,
                },
            )
            continue
        trace.emit(
            "model_call",
            question=question,
            outcome="ok",
            tokens={"input": result.input_tokens, "output": result.output_tokens},
            duration_ms=int(result.seconds * 1000),
            detail={
                "template": template_id if attempt == 0 else "repair",
                "prompt_sha256": prompt.sha256,
                "attempt": attempt + 1,
            },
        )
        return StructuredResult(value)
    return StructuredResult(None, "output failed validation after one repair", "invalid")


def model_fallback(state: WorkflowState, role: Any, result: StructuredResult[Any], summary: str) -> None:
    status = FALLBACK_STATUS[result.outcome]
    if status != "disabled":
        state.mark_degraded(f"{role} {status.replace('_', ' ')}: {result.reason}")
    state.ai_roles.append(
        AiRole(
            role=role,
            status=status,
            summary=summary,
            decision=RoleDecision(reason=result.reason, effect=f"none; {summary}"),
        )
    )

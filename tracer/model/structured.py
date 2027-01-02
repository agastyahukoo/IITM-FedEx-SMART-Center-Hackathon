import time
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from tracer.domain.package import AiRole, Attempt, RoleDecision
from tracer.model.client import (
    DisabledModelClient,
    ModelClient,
    ModelResult,
    ModelTimeout,
    ModelUnavailable,
    dumps,
)
from tracer.model.prompts import PromptLibrary, lean, seal, unsealed, untrusted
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
OUTPUT_RESERVE = {
    "planner": 1200,
    "planner_second": 400,
    "diagnostician": 1400,
    "adviser": 1200,
    "narrator": 900,
    "lead": 1100,
    "repair": 1200,
}


@dataclass
class ModelUse:
    prompt_version: str | None = None
    prompt_sha256: str | None = None
    calls: int = 0
    seconds: float = 0.0
    input_tokens: int | None = None
    output_tokens: int | None = None
    refused: list[str] = field(default_factory=list)

    def answered(self, result: ModelResult) -> None:
        if result.input_tokens is not None:
            self.input_tokens = (self.input_tokens or 0) + result.input_tokens
        if result.output_tokens is not None:
            self.output_tokens = (self.output_tokens or 0) + result.output_tokens


@dataclass
class StructuredResult[T: BaseModel]:
    value: T | None
    reason: str | None = None
    outcome: Literal["ok", "disabled", "unavailable", "timed_out", "invalid", "budget"] = "ok"
    use: ModelUse = field(default_factory=ModelUse)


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
    use = ModelUse(prompt.version, prompt.sha256)
    schema = output.model_json_schema()
    user = prompt.render(payload=dumps(seal(lean(payload))))
    reserve = OUTPUT_RESERVE[template_id]
    estimate = budget.estimate_tokens(prompt.system + user + dumps(schema))
    if not budget.can_call_model(estimate, reserve):
        trace.emit(
            "budget_limit",
            question=question,
            detail={"limit": budget.limits_hit[-1], "template": template_id},
        )
        return StructuredResult(None, budget.limits_hit[-1], "budget", use)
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
                return StructuredResult(None, "repair budget unavailable", "budget", use)
        wait = until - budget.elapsed()
        if wait < MIN_WAIT_S:
            budget.note(f"{template_id} wait limit reached: time kept for later roles")
            trace.emit(
                "budget_limit",
                question=question,
                detail={"limit": budget.limits_hit[-1], "template": template_id},
            )
            return StructuredResult(None, budget.limits_hit[-1], "budget", use)
        budget.begin_model()
        use.calls += 1
        started = time.monotonic()
        try:
            result = await client.complete(prompt.system, user, schema, reserve, wait)
        except ModelUnavailable as error:
            seconds = time.monotonic() - started
            budget.record_failure(seconds, repair=attempt == 1)
            use.seconds += seconds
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
                    "reason": type(error).__name__,
                    "tokens": "not reported for a failed call",
                },
            )
            trace.emit("degraded", question=question, detail={"reason": "inference unavailable"})
            if isinstance(error, ModelTimeout):
                return StructuredResult(None, str(error), "timed_out", use)
            return StructuredResult(None, "inference unavailable", "unavailable", use)
        budget.record_model(
            result.input_tokens,
            result.output_tokens,
            estimate,
            result.seconds,
            repair=attempt == 1,
            thinking=result.thinking_tokens,
        )
        use.seconds += result.seconds
        use.answered(result)
        previous_text = result.text
        try:
            value = output.model_validate_json(unsealed(result.text))
        except ValidationError as error:
            errors = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors())
            use.refused.append(f"answer {attempt + 1} did not match the schema")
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
                **({"queued_s": round(result.waited, 1)} if result.waited >= 0.1 else {}),
            },
        )
        return StructuredResult(value, use=use)
    return StructuredResult(None, "output failed validation after one repair", "invalid", use)


def attempt_of(purpose: Any, result: StructuredResult[Any], number: int = 1, **told: Any) -> Attempt:
    use = result.use
    status = "used" if result.outcome == "ok" else FALLBACK_STATUS[result.outcome]
    return Attempt(
        **{
            "number": number,
            "purpose": purpose,
            "status": status,
            "fallback_reason": result.reason,
            "latency_s": round(use.seconds, 2) if use.calls else None,
            "calls": use.calls,
            "input_tokens": use.input_tokens,
            "output_tokens": use.output_tokens,
            "prompt_version": use.prompt_version,
            "prompt_sha256": use.prompt_sha256,
            **told,
            "rejected": [*use.refused, *told.get("rejected", [])],
        }
    )


PURPOSE = {
    "planner": "order_checks",
    "diagnostician": "add_claims",
    "adviser": "word_advice",
    "narrator": "order_summary",
    "lead": "suggest_leads",
}


def model_fallback(state: WorkflowState, role: Any, result: StructuredResult[Any], summary: str) -> None:
    status = FALLBACK_STATUS[result.outcome]
    if status != "disabled":
        state.mark_degraded(f"{role} {status.replace('_', ' ')}: {result.reason}")
    state.ai_roles.append(
        AiRole(
            role=role,
            status=status,
            summary=summary,
            decision=RoleDecision(
                reason=result.reason,
                effect=f"none; {summary}",
                attempts=[attempt_of(PURPOSE[role], result)],
            ),
        )
    )


def focused(client: ModelClient, use: str) -> bool:
    """In focused use the model is only asked where the rules leave something open, which keeps runs fast."""
    return use == "focused" and not isinstance(client, DisabledModelClient)


def left_to_rules(client: ModelClient, use: str, state: WorkflowState, role: Any, why: str) -> bool:
    if not focused(client, use):
        return False
    state.ai_roles.append(
        AiRole(role=role, status="skipped", summary=why, decision=RoleDecision(reason=why, effect="none"))
    )
    return True

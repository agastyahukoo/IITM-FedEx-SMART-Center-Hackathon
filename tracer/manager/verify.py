import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from tracer.manager.ollama import OllamaAdmin, OllamaError
from tracer.model.client import ModelClient, ModelUnavailable
from tracer.model.schemas import DiagnosticianOutput

SYSTEM = (
    "You are a read-only investigation assistant. You cannot change any system. "
    "Every factual statement must reference evidence IDs from the provided list. Reply with JSON matching the schema only."
)
USER = (
    "Evidence E1: a batch job failed with the message 'unknown column amount_cents'. "
    "Evidence E2: the input table schema changed and no longer has a column named amount_cents. "
    "Write one claim that links the schema change to the failure, cite the evidence ids, "
    "list any open questions, and propose a grade."
)


@dataclass
class Check:
    check_id: str
    label: str
    passed: bool
    detail: str


@dataclass
class Verification:
    name: str
    digest: str
    ollama_version: str | None
    checks: list[Check] = field(default_factory=list)
    tokens_per_second: float | None = None

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(check.passed for check in self.checks)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "digest": self.digest,
            "ollama_version": self.ollama_version,
            "passed": self.passed,
            "tokens_per_second": self.tokens_per_second,
            "checks": [vars(check) for check in self.checks],
        }


def speed_of(response: dict[str, Any]) -> float | None:
    tokens, nanoseconds = response.get("eval_count"), response.get("eval_duration")
    if not tokens or not nanoseconds:
        return None
    return float(round(tokens / (nanoseconds / 1e9), 1))


async def verify_online(client: ModelClient, name: str, digest: str, timeout_s: float) -> Verification:
    result = Verification(name, digest, None)
    try:
        reply = await client.complete(SYSTEM, USER, DiagnosticianOutput.model_json_schema(), 1400, timeout_s)
    except ModelUnavailable as error:
        result.checks.append(Check("responds", "Responds to a prompt", False, str(error)))
        return result
    answered = bool(reply.text.strip())
    said = "It answered." if answered else "It returned an empty answer."
    result.checks.append(Check("responds", "Responds to a prompt", answered, said))
    try:
        DiagnosticianOutput.model_validate_json(reply.text)
        passed, detail = True, "The answer matched Tracer's schema."
    except ValidationError as error:
        passed = False
        detail = f"The answer did not match the schema: {error.error_count()} problem(s)."
    result.checks.append(Check("structured", "Returns valid structured output", passed, detail))
    if passed and reply.output_tokens and reply.seconds > 0:
        result.tokens_per_second = round(reply.output_tokens / reply.seconds, 1)
    detail = "The provider manages the version. Tracer records the name of the model with every result."
    result.checks.append(Check("digest", "The model is named in every result", True, detail))
    return result


async def verify_model(ollama: OllamaAdmin, name: str, timeout_s: float) -> Verification:
    installed = {m.name: m for m in await ollama.installed()}
    found = installed.get(name)
    version = await ollama.version() if found else None
    result = Verification(name, found.digest if found else "", version)
    if found is None:
        result.checks.append(Check("installed", "Model is installed", False, "The model is not installed."))
        return result
    try:
        reply = await ollama.chat(
            name, [{"role": "user", "content": "Reply with the single word: ready"}], None, timeout_s
        )
        text = str(reply.get("message", {}).get("content", "")).strip()
        result.checks.append(
            Check(
                "responds",
                "Responds to a prompt",
                bool(text),
                "It answered." if text else "It returned an empty answer.",
            )
        )
    except OllamaError as error:
        result.checks.append(Check("responds", "Responds to a prompt", False, str(error)))
        return result
    try:
        reply = await ollama.chat(
            name,
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}],
            DiagnosticianOutput.model_json_schema(),
            timeout_s,
            remote=found.remote is not None,
        )
        content = str(reply.get("message", {}).get("content", ""))
        DiagnosticianOutput.model_validate_json(content)
        result.checks.append(
            Check(
                "structured", "Returns valid structured output", True, "The answer matched Tracer's schema."
            )
        )
        result.tokens_per_second = speed_of(reply)
    except ValidationError as error:
        result.checks.append(
            Check(
                "structured",
                "Returns valid structured output",
                False,
                f"The answer did not match the schema: {error.error_count()} problem(s).",
            )
        )
    except (OllamaError, json.JSONDecodeError) as error:
        result.checks.append(Check("structured", "Returns valid structured output", False, str(error)))
    recorded = found.digest.startswith("sha256:") or len(found.digest) >= 12
    result.checks.append(
        Check(
            "digest",
            "Exact version is recorded",
            recorded,
            f"Digest {found.digest[:19]}." if recorded else "Ollama did not report a digest for this model.",
        )
    )
    return result

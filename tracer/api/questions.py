"""Questions about one incident, answered from its own report and records.

With a model, every sentence has to cite a record and may only use names and numbers that the cited text holds;
a sentence that fails is dropped. Without a model, or when nothing survives, the best matching records are shown.
"""

import json
import re
import secrets
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Engine, text

from tracer.api.deps import Principal, current_principal, get_engine, require_csrf
from tracer.api.routes_packages import package_with_review_in
from tracer.db.access import as_session
from tracer.gateway.adapters.base import RawRecord
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.sanitise.pipeline import Sanitiser
from tracer.model.client import dumps
from tracer.model.prompts import PromptLibrary, lean, seal, trusted
from tracer.model.schemas import AnswerOutput
from tracer.worker.grounding import STOP, sentences_of, stem, unsupported

router = APIRouter()
MOST_RECORDS = 22
EXCERPT = 420
ANSWER_TOKENS = 700
ANSWER_S = 240.0
SHOWN = 4
WORDS = re.compile(r"[A-Za-z0-9]{2,}")
NO_ANSWER = "The records of this incident do not answer that."
ASKING = {"who", "did", "does", "was", "were", "tell", "show", "explain", "happen", "happened"}


class QuestionIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)


def words_of(written: str) -> set[str]:
    spread = re.sub(r"([a-z])([A-Z])", r"\1 \2", written).replace("_", " ")
    return {stem(w) for w in WORDS.findall(spread) if w.lower() not in STOP and w.lower() not in ASKING}


def texts_of(package: dict[str, Any]) -> dict[str, str]:
    """Every citable thing in a report: records by E id, claims by C id."""
    records = {
        r["evidence_id"]: " ".join(
            (
                r["evidence_id"],
                r["source_type"],
                r.get("event_time") or "",
                r["excerpt"] or "",
                json.dumps(r["values"], default=str),
            )
        )
        for r in package["evidence"]["records"]
    }
    return records | {c["claim_id"]: c["statement"] for c in package["diagnosis"]["claims"]}


def closest(package: dict[str, Any], question: str, most: int) -> list[dict[str, Any]]:
    """Records that share the most, and the rarest, words with the question."""
    records = [r for r in package["evidence"]["records"] if r["excerpt"]]
    asked = words_of(question)
    held = {r["evidence_id"]: words_of(f"{r['source_type']} {r['excerpt']}") for r in records}
    common = {w: sum(w in found for found in held.values()) for w in asked}
    score = {i: sum(1 / common[w] for w in asked & found) for i, found in held.items()}
    ranked = sorted(records, key=lambda r: (-score[r["evidence_id"]], int(r["evidence_id"][1:])))
    return [r for r in ranked if score[r["evidence_id"]] > 0][:most]


def offered(package: dict[str, Any], question: str) -> list[dict[str, Any]]:
    """What fits the question, then what the conclusion rests on."""
    cited = {i for c in package["diagnosis"]["claims"] for i in c["supporting_ids"]}
    by_id = {r["evidence_id"]: r for r in package["evidence"]["records"] if r["excerpt"]}
    chosen = [r["evidence_id"] for r in closest(package, question, MOST_RECORDS * 2 // 3)]
    chosen += [i for i in by_id if i in cited]
    return [by_id[i] for i in dict.fromkeys(chosen)][:MOST_RECORDS]


def payload_of(package: dict[str, Any], question: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    found, seen, advice = package["diagnosis"], package["observation"], package["recommendation"]
    return {
        "question": question,
        "report": {
            "verdict": trusted(str(seen["verdict"])),
            "failing_component": seen["locations"].get("first_failing_component"),
            "cause": found["root_cause_statement"],
            "confidence": trusted(str(found["cause_grade"])),
            "proposed_next_step": advice.get("description"),
            "not_known": found["missing_checks"][:4],
        },
        "claims": [{"id": c["claim_id"], "statement": c["statement"]} for c in found["claims"]][:12],
        "records": [
            {
                "id": r["evidence_id"],
                "type": trusted(r["source_type"]),
                "time": r.get("event_time"),
                "text": r["excerpt"][:EXCERPT],
            }
            for r in records
        ],
    }


def checked(answer: AnswerOutput, package: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Keep the sentences that their citations support."""
    known = texts_of(package)
    found = package["diagnosis"]
    report = f"{found['root_cause_statement']} {package['recommendation'].get('description') or ''}"
    kept, dropped = [], 0
    for sentence in answer.sentences:
        cites = [i for i in dict.fromkeys(sentence.cites) if i in known]
        cited = " ".join(known[i] for i in cites)
        if not cites or any(unsupported(s, f"{cited} {report}") for s in sentences_of(sentence.text)):
            dropped += 1
            continue
        kept.append({"text": sentence.text.strip(), "cites": cites})
    return kept, dropped


async def ask_model(
    request: Request, package: dict[str, Any], question: str, principal: Principal
) -> tuple[AnswerOutput | None, str | None]:
    """The model's answer, or why there is none."""
    settings = request.app.state.settings
    if not settings.model.enabled:
        return None, "No model is in use."
    prompt = PromptLibrary(settings.prompts_dir).get("answer")
    records = offered(package, question)
    body = {
        "system": prompt.system,
        "user": prompt.render(payload=dumps(seal(lean(payload_of(package, question, records))))),
        "answer_schema": AnswerOutput.model_json_schema(),
        "max_output_tokens": ANSWER_TOKENS,
        "timeout_s": ANSWER_S,
    }
    client: httpx.AsyncClient = request.app.state.models_http
    try:
        response = await client.post(
            "/complete", json=body, headers={"x-tracer-user": principal.username}, timeout=ANSWER_S + 5
        )
    except httpx.HTTPError:
        return None, "The model service is not reachable."
    if response.status_code >= 400:
        detail = response.json().get("detail") if "json" in response.headers.get("content-type", "") else None
        return None, str(detail or "The model did not answer.")
    try:
        return AnswerOutput.model_validate_json(response.json()["text"]), None
    except (ValidationError, KeyError, ValueError):
        return None, "The model's answer could not be read."


def masked(question: str) -> str:
    safe = Sanitiser(MemoryAliasStore()).run(
        "question",
        RawRecord(
            source_type="review",
            locator={},
            origin_key="question",
            fields={"text": " ".join(question.split())},
            allow=["text"],
            text_fields=["text"],
        ),
    )
    held = safe.values.get("text")
    if safe.flags or safe.excerpt_omitted_reason or not held:
        raise HTTPException(
            status_code=422,
            detail="Please rephrase the question without sensitive or instruction-like content",
        )
    return str(held)


@router.post("/incidents/{incident_id}/questions")
async def ask(
    incident_id: str,
    body: QuestionIn,
    request: Request,
    engine: Annotated[Engine, Depends(get_engine)],
    principal: Annotated[Principal, Depends(require_csrf)],
) -> dict[str, Any]:
    question = masked(body.question)
    scoped = as_session(engine, principal.session_token)
    with scoped.connect() as connection:
        revision = connection.scalar(
            text("select max(revision) from packages where incident_id = :i"), {"i": incident_id}
        )
        if revision is None:
            raise HTTPException(status_code=404, detail="this incident has no report yet")
        package = package_with_review_in(connection, incident_id, revision)
    answer, problem = await ask_model(request, package, question, principal)
    sentences, dropped = checked(answer, package) if answer else ([], 0)
    held: dict[str, Any] = {
        "source": "model" if sentences else "records",
        "sentences": sentences,
        "missing": (answer.missing if answer and not sentences else None),
        "dropped": dropped,
        "note": problem,
        "records": []
        if sentences
        else [
            {"evidence_id": r["evidence_id"], "source_type": r["source_type"], "text": r["excerpt"][:300]}
            for r in closest(package, question, SHOWN)
        ],
    }
    if not sentences and not held["records"] and not held["missing"]:
        held["missing"] = NO_ANSWER
    row = {
        "q": f"qst_{secrets.token_hex(8)}",
        "i": incident_id,
        "r": revision,
        "u": principal.username,
        "t": question,
        "a": json.dumps(held),
    }
    with scoped.begin() as connection:
        connection.execute(
            text(
                "insert into questions (question_id, incident_id, revision, asked_by, question, answer)"
                " values (:q, :i, :r, :u, :t, cast(:a as jsonb))"
            ),
            row,
        )
    return {
        "question_id": row["q"],
        "question": question,
        "revision": revision,
        "asked_by": row["u"],
        "answer": held,
    }


@router.get("/incidents/{incident_id}/questions")
def asked(
    incident_id: str,
    engine: Annotated[Engine, Depends(get_engine)],
    principal: Annotated[Principal, Depends(current_principal)],
) -> list[dict[str, Any]]:
    with as_session(engine, principal.session_token).connect() as connection:
        rows = (
            connection.execute(
                text(
                    "select question_id, question, revision, asked_by, answer, created_at from questions"
                    " where incident_id = :i order by created_at desc limit 50"
                ),
                {"i": incident_id},
            )
            .mappings()
            .all()
        )
    return [{**row, "created_at": row["created_at"].isoformat()} for row in reversed(rows)]

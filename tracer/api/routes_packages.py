import json
import threading
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import Connection, Engine, text

from tracer.api.deps import Principal, current_principal, get_engine, require_csrf
from tracer.common.ids import new_run_id
from tracer.db.access import as_session, project_allowed
from tracer.domain.decision import outcome_label, subject_of, validation_gap, with_subject
from tracer.exports.render import render_html, render_markdown
from tracer.exports.trace import trace_ndjson, usage_of
from tracer.gateway.adapters.base import RawRecord
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.sanitise.pipeline import Sanitiser
from tracer.gateway.sanitise.text import WITHHELD, iter_strings
from tracer.rehearsal.draft import MOST_TEXT, try_draft

router = APIRouter()
Engines = Annotated[Engine, Depends(get_engine)]
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(require_csrf)]
QUESTION_LIMIT = 500
STATES = {"approve": "approved", "reject": "rejected", "request_more": "more_requested"}


TRIALS = threading.BoundedSemaphore(2)


class DraftIn(BaseModel):
    evidence_id: str = Field(pattern=r"^E\d{1,6}$")
    text: str = Field(min_length=1, max_length=MOST_TEXT)


class ReviewIn(BaseModel):
    fingerprint: str
    expected_revision: int
    idempotency_key: str = Field(min_length=8, max_length=80)
    decision: Literal["approve", "reject", "request_more"]
    reason: str | None = Field(default=None, max_length=2000)
    question: str | None = Field(default=None, max_length=QUESTION_LIMIT)


def load_package(connection: Connection, incident_id: str, revision: int) -> dict[str, Any]:
    row = connection.execute(
        text("select content from packages where incident_id = :i and revision = :r"),
        {"i": incident_id, "r": revision},
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="package not found")
    content: dict[str, Any] = row[0]
    return content


def unreadable(package: dict[str, Any]) -> bool:
    decided = [package["diagnosis"]["root_cause_statement"], package["recommendation"]]
    return any(WITHHELD in value for part in decided for _, value in iter_strings(part))


def review_record(connection: Connection, incident_id: str, revision: int) -> dict[str, Any]:
    row = connection.execute(
        text(
            "select r.decision, r.created_at, r.reason, r.question, r.follow_up_run_id, v.username, r.fingerprint"
            " from review_events r join reviewers v on v.reviewer_id = r.reviewer_id"
            " where r.incident_id = :i and r.revision = :r and r.terminal"
        ),
        {"i": incident_id, "r": revision},
    ).first()
    if row is None:
        return {"review_required": True, "decision_state": "awaiting_review"}
    return {
        "review_required": True,
        "decision_state": STATES[row[0]],
        "decided_at": row[1].isoformat(),
        "reason": row[2],
        "question": row[3],
        "follow_up_run_id": row[4],
        "reviewer_reference": row[5],
        "reviewed_fingerprint": row[6],
    }


def package_with_review(engine: Engine, incident_id: str, revision: int) -> dict[str, Any]:
    with engine.connect() as connection:
        return package_with_review_in(connection, incident_id, revision)


@router.get("/incidents/{incident_id}/packages/{revision}")
def get_package(incident_id: str, revision: int, engine: Engines, principal: Reader) -> JSONResponse:
    return JSONResponse(
        package_with_review(as_session(engine, principal.session_token), incident_id, revision)
    )


@router.get("/incidents/{incident_id}/packages/{revision}/report.html")
def get_report(incident_id: str, revision: int, engine: Engines, principal: Reader) -> HTMLResponse:
    return HTMLResponse(
        render_html(package_with_review(as_session(engine, principal.session_token), incident_id, revision))
    )


@router.get("/incidents/{incident_id}/packages/{revision}/report.md")
def get_markdown(incident_id: str, revision: int, engine: Engines, principal: Reader) -> PlainTextResponse:
    return PlainTextResponse(
        render_markdown(
            package_with_review(as_session(engine, principal.session_token), incident_id, revision)
        )
    )


@router.post("/incidents/{incident_id}/packages/{revision}/trial")
def try_edited_file(
    incident_id: str, revision: int, body: DraftIn, engine: Engines, principal: Writer
) -> JSONResponse:
    if principal.role not in {"reviewer", "admin"}:
        raise HTTPException(status_code=403, detail="this account can only read")
    package = package_with_review(as_session(engine, principal.session_token), incident_id, revision)
    if not TRIALS.acquire(timeout=10):
        raise HTTPException(status_code=429, detail="other drafts are being tried; try again in a moment")
    try:
        return JSONResponse(try_draft(package, body.evidence_id, body.text).model_dump(mode="json"))
    finally:
        TRIALS.release()


@router.post("/incidents/{incident_id}/packages/{revision}/review")
def review(
    incident_id: str, revision: int, body: ReviewIn, engine: Engines, principal: Writer
) -> JSONResponse:
    if principal.role != "reviewer":
        raise HTTPException(status_code=403, detail="only reviewers may record decisions")
    body.reason, body.question = (
        " ".join(t.split()) or None if t else None for t in (body.reason, body.question)
    )
    if body.decision != "request_more":
        body.question = None
    if body.decision == "reject" and not (body.reason or "").strip():
        raise HTTPException(status_code=422, detail="a reason is required to reject")
    if body.decision == "request_more" and not (body.question or "").strip():
        raise HTTPException(status_code=422, detail="a question is required to request more work")
    for field in ("reason", "question"):
        note = getattr(body, field)
        if note:
            safe = Sanitiser(MemoryAliasStore()).run(
                "review",
                RawRecord(
                    source_type="review",
                    locator={},
                    origin_key="review",
                    fields={"text": note},
                    allow=["text"],
                    text_fields=["text"],
                ),
            )
            if safe.flags:
                setattr(body, field, "[Flagged review text withheld]")
                continue
            if safe.excerpt_omitted_reason or not safe.values.get("text"):
                raise HTTPException(
                    status_code=422,
                    detail="Please rephrase the review without sensitive or instruction-like content",
                )
            setattr(body, field, safe.values["text"])
    with as_session(engine, principal.session_token).begin() as connection:
        project = connection.scalar(
            text("select project_scope from incidents where incident_id = :i"), {"i": incident_id}
        )
        if project is None:
            raise HTTPException(status_code=404, detail="incident not found")
        if not project_allowed(connection, project, "review"):
            raise HTTPException(status_code=403, detail="project reviewer role required")
        connection.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"review:{incident_id}"})
        prior = connection.execute(
            text(
                "select incident_id, revision, decision, follow_up_run_id, reviewer_id, fingerprint, reason, question"
                " from review_events where incident_id = :i and idempotency_key = :k"
            ),
            {"k": body.idempotency_key, "i": incident_id},
        ).first()
        if prior is not None:
            sent = (incident_id, revision, body.decision, principal.reviewer_id, body.fingerprint)
            if (*prior[:3], *prior[4:6]) != sent or tuple(prior[6:8]) != (body.reason, body.question):
                raise HTTPException(
                    status_code=409, detail="idempotency key already used for a different decision"
                )
            stored = load_package(connection, incident_id, revision)
            return JSONResponse(
                {**recorded(stored, prior[2]), "follow_up_run_id": prior[3], "replayed": True}
            )
        current = connection.execute(
            text("select current_revision from incidents where incident_id = :i"), {"i": incident_id}
        ).scalar_one_or_none()
        if current is None:
            raise HTTPException(status_code=404, detail="incident not found")
        package = load_package(connection, incident_id, revision)
        stale = (
            current != revision
            or body.expected_revision != revision
            or body.fingerprint != package["fingerprint"]
        )
        if stale:
            latest = package_with_review_in(connection, incident_id, current) if current else None
            return JSONResponse({"detail": "the package changed", "latest": latest}, status_code=409)
        if review_record(connection, incident_id, revision)["decision_state"] != "awaiting_review":
            raise HTTPException(status_code=409, detail="this revision already has a decision")
        if body.decision == "approve" and unreadable(package):
            raise HTTPException(
                status_code=422,
                detail="part of the cause or the proposal was withheld, so it cannot be approved; reject it or request more",
            )
        if body.decision == "approve" and (untried := validation_gap(package)):
            raise HTTPException(status_code=422, detail=untried)
        follow_up = None
        if body.decision == "request_more":
            follow_up = queue_follow_up(
                connection, incident_id, package, (body.question or "").strip()[:QUESTION_LIMIT]
            )
        connection.execute(
            text(
                "insert into review_events (incident_id, revision, fingerprint, decision, reviewer_id, reason, question,"
                " idempotency_key, follow_up_run_id, terminal) values (:i, :r, :f, :d, :u, :why, :q, :k, :run, true)"
            ),
            {
                "i": incident_id,
                "r": revision,
                "f": body.fingerprint,
                "d": body.decision,
                "u": principal.reviewer_id,
                "why": body.reason,
                "q": body.question,
                "k": body.idempotency_key,
                "run": follow_up,
            },
        )
        if body.decision == "approve":
            record_past_incident(connection, incident_id, package)
        status = {"approve": "approved", "reject": "rejected", "request_more": "investigating"}[body.decision]
        connection.execute(
            text("update incidents set status = :s where incident_id = :i"), {"s": status, "i": incident_id}
        )
    return JSONResponse(
        {**recorded(package, body.decision), "follow_up_run_id": follow_up, "replayed": False}
    )


def recorded(package: dict[str, Any], decision: str) -> dict[str, Any]:
    subject = subject_of(package)
    return {
        "decision": decision,
        "subject": subject,
        "outcome": outcome_label(STATES[decision], subject["kind"]),
    }


def record_past_incident(connection: Connection, incident_id: str, package: dict[str, Any]) -> None:
    diagnosis, observation = package["diagnosis"], package["observation"]
    summary = {
        "asset": observation["locations"]["alerting_asset"],
        "component": observation["locations"]["first_failing_component"],
        "failure_class": diagnosis["failure_class"],
        "cause_grade": diagnosis["cause_grade"],
        "root_cause": diagnosis["root_cause_statement"],
        "decision": outcome_label("approved", subject_of(package)["kind"]),
        "resolution": "not confirmed",
    }
    body = " ".join(str(v) for v in summary.values() if v)
    connection.execute(
        text(
            "insert into past_incidents (incident_id, closed_at, summary, body)"
            " values (:i, now(), cast(:s as jsonb), :b) on conflict (incident_id) do nothing"
        ),
        {"i": incident_id, "s": json.dumps(summary), "b": body},
    )


def package_with_review_in(connection: Connection, incident_id: str, revision: int) -> dict[str, Any]:
    content = dict(load_package(connection, incident_id, revision))
    content["review"] = with_subject(content, review_record(connection, incident_id, revision))
    return content


def queue_follow_up(connection: Connection, incident_id: str, package: dict[str, Any], question: str) -> str:
    parent = package["identity"]["run_id"]
    run_id = new_run_id()
    connection.execute(
        text(
            "insert into runs (run_id, incident_id, parent_run_id, follow_up_question, data_cutoff, deadline,"
            " accepted_at, wall_clock_s, status) select cast(:n as varchar), incident_id, cast(:p as varchar), cast(:q as text), data_cutoff,"
            " now() + make_interval(secs => coalesce(wall_clock_s, 900)), now(), coalesce(wall_clock_s, 900), 'queued'"
            " from runs where run_id = :p"
        ),
        {"n": run_id, "p": parent, "q": question},
    )
    connection.execute(
        text("insert into run_scopes (run_id, scope) select :n, scope from run_scopes where run_id = :p"),
        {"n": run_id, "p": parent},
    )
    return run_id


@router.get("/runs/{run_id}/trace")
def get_trace(run_id: str, engine: Engines, principal: Reader) -> PlainTextResponse:
    with as_session(engine, principal.session_token).connect() as connection:
        if not connection.scalar(text("select 1 from runs where run_id = :r"), {"r": run_id}):
            raise HTTPException(status_code=404, detail="run not found")
        return PlainTextResponse(trace_ndjson(connection, run_id), media_type="application/x-ndjson")


@router.get("/runs/{run_id}/usage")
def get_usage(run_id: str, engine: Engines, principal: Reader) -> JSONResponse:
    with as_session(engine, principal.session_token).connect() as connection:
        usage = usage_of(connection, run_id)
    if usage is None:
        raise HTTPException(status_code=404, detail="usage not recorded for this run")
    return JSONResponse(usage)

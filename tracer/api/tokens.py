"""Access tokens: a person's own read-only key for tools such as Claude Code and Codex.

A token sees exactly the projects its owner sees, cannot decide or change anything, and ends with the account.
"""

import secrets
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from tracer.api.deps import Principal, current_principal, get_engine, require_csrf, token_digest
from tracer.common.timeutil import utcnow

router = APIRouter()
PREFIX = "trc_"
MOST_TOKENS = 20
SHOWN = 16


class TokenIn(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    days: int = Field(default=90, ge=1, le=365)


def listed(engine: Engine, principal: Principal) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "select left(token_hash, :n) as token_id, label, created_at, expires_at, last_seen_at"
                    " from sessions where reviewer_id = :r and label is not null and expires_at > now()"
                    " order by created_at"
                ),
                {"r": principal.reviewer_id, "n": SHOWN},
            )
            .mappings()
            .all()
        )
    return [{k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()} for row in rows]


@router.get("/tokens")
def tokens(
    engine: Annotated[Engine, Depends(get_engine)],
    principal: Annotated[Principal, Depends(current_principal)],
) -> dict[str, Any]:
    return {"tokens": listed(engine, principal)}


@router.post("/tokens", status_code=201)
def create_token(
    body: TokenIn,
    engine: Annotated[Engine, Depends(get_engine)],
    principal: Annotated[Principal, Depends(require_csrf)],
) -> dict[str, Any]:
    if len(listed(engine, principal)) >= MOST_TOKENS:
        raise HTTPException(status_code=409, detail=f"an account holds at most {MOST_TOKENS} tokens")
    token = PREFIX + secrets.token_urlsafe(32)
    with engine.begin() as connection:
        connection.execute(
            text(
                "insert into sessions (token_hash, reviewer_id, csrf_secret, expires_at, label)"
                " values (:t, :r, :c, :e, :l)"
            ),
            {
                "t": token_digest(token),
                "r": principal.reviewer_id,
                "c": secrets.token_urlsafe(16),
                "e": utcnow() + timedelta(days=body.days),
                "l": " ".join(body.label.split()),
            },
        )
    return {"token": token, "tokens": listed(engine, principal)}


@router.delete("/tokens/{token_id}")
def revoke_token(
    token_id: str,
    engine: Annotated[Engine, Depends(get_engine)],
    principal: Annotated[Principal, Depends(require_csrf)],
) -> dict[str, Any]:
    with engine.begin() as connection:
        gone = connection.execute(
            text(
                "delete from sessions where reviewer_id = :r and label is not null and left(token_hash, :n) = :i"
            ),
            {"r": principal.reviewer_id, "i": token_id, "n": SHOWN},
        ).rowcount
    if not gone:
        raise HTTPException(status_code=404, detail="unknown token")
    return {"tokens": listed(engine, principal)}


def token_principal(
    engine: Annotated[Engine, Depends(get_engine)], authorization: Annotated[str | None, Header()] = None
) -> Principal:
    """Whoever holds the access token in the Authorization header. A browser session is not accepted."""
    scheme, _, token = (authorization or "").partition(" ")
    refused = HTTPException(
        status_code=401, detail="a Tracer access token is required", headers={"WWW-Authenticate": "Bearer"}
    )
    if scheme.lower() != "bearer" or not token.startswith(PREFIX):
        raise refused
    with engine.begin() as connection:
        row = connection.execute(
            text(
                "update sessions s set last_seen_at = now() from reviewers r where r.reviewer_id = s.reviewer_id"
                " and s.token_hash = :t and s.label is not null and s.expires_at > now() and r.disabled_at is null"
                " returning r.reviewer_id, r.username, r.role"
            ),
            {"t": token_digest(token.strip())},
        ).first()
    if row is None:
        raise refused
    return Principal(row[0], row[1], row[2], "", session_token=token.strip())

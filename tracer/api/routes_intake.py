import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import Engine, text

from tracer.api.channels import (
    ChannelError,
    Channels,
    NotAllowed,
    NotAuthentic,
    PagerDutyChannel,
    Signal,
    SlackChannel,
    TeamsChannel,
    Unreadable,
)
from tracer.api.deps import get_engine, get_settings_dep
from tracer.api.intake import accept_signal
from tracer.api.schemas import RunAccepted
from tracer.common.logging import get_logger
from tracer.common.settings import Settings
from tracer.common.timeutil import utcnow
from tracer.db.access import as_intake

router = APIRouter()
log = get_logger("api")
Held = PagerDutyChannel | SlackChannel | TeamsChannel
UNKNOWN_CALLER = "unknown channel or bad signature"


def get_channels(request: Request) -> Channels:
    channels: Channels = request.app.state.channels
    return channels


async def limited_body(request: Request, limit: int) -> bytes:
    raw = bytearray()
    async for block in request.stream():
        raw += block
        if len(raw) > limit:
            raise HTTPException(status_code=413, detail="body too large")
    return bytes(raw)


def accept(engine: Engine, settings: Settings, channel: Held, secret: str, signal: Signal) -> RunAccepted:
    with engine.connect() as connection:
        enforced = connection.scalar(text("select tracer_enforced()"))
    bound = as_intake(engine, channel.project.strip().casefold(), secret) if enforced else engine
    body: dict[str, Any] = {
        "source_event_id": signal.event,
        "fired_at": signal.fired_at,
        "rule": signal.rule,
        "message": signal.words,
        "source": channel.provider,
        "project": channel.project,
        "environment": channel.environment,
        **({"resource": signal.resource} if signal.resource else {}),
    }
    return accept_signal(bound, settings, body, link=signal.link)


def answered(channel: Held, settings: Settings, accepted: RunAccepted) -> dict[str, Any]:
    address = f"{settings.auth.public_url.rstrip('/')}/#/incidents/{accepted.incident_id}"
    started = "Already under investigation" if accepted.duplicate else "Investigation started"
    words = f"{started}: {address} (sign in to Tracer to read and decide)"
    if isinstance(channel, TeamsChannel):
        return {"type": "message", "text": words}
    return {"response_type": "ephemeral", "text": words}


@router.post("/intake/{name}")
async def receive(
    name: str,
    request: Request,
    engine: Annotated[Engine, Depends(get_engine)],
    settings: Annotated[Settings, Depends(get_settings_dep)],
    channels: Annotated[Channels, Depends(get_channels)],
) -> dict[str, Any]:
    raw = await limited_body(request, settings.webhook.max_body_bytes)
    channel, now = channels.named(name), utcnow()
    if channel is None:
        raise HTTPException(status_code=401, detail=UNKNOWN_CALLER)
    try:
        secret = channel.signing_secret(request.headers, raw, now)
        found = channel.read(raw, request.headers.get("content-type", ""), now)
    except NotAuthentic as error:
        raise HTTPException(status_code=401, detail=UNKNOWN_CALLER) from error
    except NotAllowed as error:
        log.warning("intake_refused", channel=name, reason=str(error))
        raise HTTPException(status_code=403, detail=str(error)) from error
    except Unreadable as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ChannelError as error:
        log.error("intake_misconfigured", channel=name, reason=str(error))
        raise HTTPException(status_code=503, detail="this channel is not ready") from error
    if found.signal is None:
        return found.reply
    accepted = await asyncio.to_thread(accept, engine, settings, channel, secret, found.signal)
    log.info("intake_accepted", channel=name, duplicate=accepted.duplicate)
    if found.replies:
        return answered(channel, settings, accepted)
    return accepted.model_dump(mode="json")

"""Sends the notes that investigations leave to Slack, Microsoft Teams or a webhook of your own.

Every address is checked against the allowed domains when it is saved and again before each message. Addresses
are kept encrypted, because whoever knows a Slack or Teams address can post with it.
"""

import asyncio
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import structlog
from sqlalchemy import Engine, text

from tracer.common.egress import DomainStore, HostRefused, place_of
from tracer.common.sealing import SealError, seal, unseal
from tracer.common.settings import Settings
from tracer.common.transport import client_tls

Kind = Literal["slack", "teams", "webhook"]
LABELS = {"slack": "Slack", "teams": "Microsoft Teams", "webhook": "Webhook"}
TOLD = {
    "REAL": "Incident",
    "FALSE_ALARM": "False alarm",
    "RECOVERED": "Recovered by itself",
    "INCONCLUSIVE": "Needs a person",
}
MOST_ATTEMPTS = 6
FIRST_WAIT_S = 20
MOST_CHANNELS = 30
SEND_S = 10.0
log = structlog.get_logger()


class BadChannel(ValueError):
    """The channel cannot be saved as written."""


def clipped(said: str, most: int) -> str:
    return said if len(said) <= most else said[: most - 1].rstrip() + "…"


def slack_safe(said: str) -> str:
    return said.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def title_of(body: dict[str, Any]) -> str:
    what = TOLD.get(str(body.get("verdict")), "Report")
    return f"{what}: {body.get('component') or 'an unconfirmed component'}"


def facts_of(body: dict[str, Any]) -> list[tuple[str, str]]:
    wanted = (("Project", "project"), ("Environment", "environment"), ("Confidence", "confidence"))
    return [(label, str(body[key])) for label, key in wanted if body.get(key)]


def slack(body: dict[str, Any], link: str, detail: bool) -> dict[str, Any]:
    title = slack_safe(title_of(body)) if detail else "A Tracer report is ready"
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": clipped(title, 140)}},
    ]
    if detail:
        cause = slack_safe(clipped(str(body.get("cause") or ""), 1200))
        blocks.append(
            {"type": "section", "text": {"type": "mrkdwn", "text": cause or "No cause is established."}}
        )
        fields = [{"type": "mrkdwn", "text": f"*{k}*\n{slack_safe(v)}"} for k, v in facts_of(body)]
        if fields:
            blocks.append({"type": "section", "fields": fields})
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"<{link}|Open the report>"}})
    return {"text": title, "blocks": blocks}


def teams(body: dict[str, Any], link: str, detail: bool) -> dict[str, Any]:
    title = title_of(body) if detail else "A Tracer report is ready"
    parts: list[dict[str, Any]] = [
        {"type": "TextBlock", "size": "Medium", "weight": "Bolder", "text": clipped(title, 140), "wrap": True}
    ]
    if detail:
        cause = clipped(str(body.get("cause") or "No cause is established."), 1200)
        parts.append({"type": "TextBlock", "text": cause, "wrap": True})
        parts.append({"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in facts_of(body)]})
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": parts,
        "actions": [{"type": "Action.OpenUrl", "title": "Open the report", "url": link}],
    }
    return {
        "type": "message",
        "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}],
    }


def webhook(body: dict[str, Any], link: str, detail: bool) -> dict[str, Any]:
    kept = body if detail else {k: body.get(k) for k in ("project", "environment", "revision")}
    return {"event": "report.ready", "link": link, **kept}


SHAPES = {"slack": slack, "teams": teams, "webhook": webhook}


def signature(secret: str, stamp: str, content: bytes) -> str:
    """The receiver computes the same value from the timestamp, a dot and the raw body."""
    return "sha256=" + hmac.new(secret.encode(), stamp.encode() + b"." + content, hashlib.sha256).hexdigest()


class Notifier:
    def __init__(
        self, engine: Engine, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.domains = DomainStore(engine, settings)
        self.client = httpx.AsyncClient(
            transport=transport,
            proxy=(settings.manager.search_proxy or None) if transport is None else None,
            timeout=SEND_S,
            verify=client_tls(settings),
        )

    def listing(self) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = (
                connection.execute(
                    text(
                        "select c.channel_id, c.kind, c.label, c.host, c.project_scope, c.when_to_send, c.with_detail,"
                        " c.added_by, c.sealed_secret is not null as signed, last.status, last.problem, last.created_at"
                        " from notify_channels c left join lateral (select status, problem, created_at from notices n"
                        " where n.channel_id = c.channel_id order by notice_id desc limit 1) last on true"
                        " order by c.added_at"
                    )
                )
                .mappings()
                .all()
            )
        return [
            {k: v for k, v in row.items() if k not in {"status", "problem", "created_at"}}
            | {
                "last": {
                    "status": row["status"],
                    "problem": row["problem"],
                    "at": row["created_at"].isoformat(),
                }
                if row["status"]
                else None
            }
            for row in rows
        ]

    def add(
        self,
        kind: Kind,
        address: str,
        user: str,
        label: str = "",
        project: str | None = None,
        when: str = "incidents",
        detail: bool = False,
        allow_domain: bool = False,
    ) -> dict[str, Any]:
        parts = urlsplit(address.strip())
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" and place_of(host) != "here":
            raise BadChannel("The address has to start with https://.")
        if not host or parts.username or parts.password:
            raise BadChannel("Paste the whole address that the service gave you.")
        if kind == "slack" and (host != "hooks.slack.com" or not parts.path.startswith("/")):
            raise BadChannel("A Slack address starts with https://hooks.slack.com/.")
        if len(self.listing()) >= MOST_CHANNELS:
            raise BadChannel(f"Tracer holds at most {MOST_CHANNELS} channels.")
        keys = self.settings.accepted("connection_key")
        sealed = seal(address.strip(), keys)
        if allow_domain and not self.domains.allows(host):
            self.domains.add(host, f"{LABELS[kind]} notifications", user)
        self.domains.require(host)
        secret = secrets.token_urlsafe(32) if kind == "webhook" else ""
        channel = f"ntf_{secrets.token_hex(6)}"
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "insert into notify_channels (channel_id, kind, label, host, sealed_address, sealed_secret,"
                    " project_scope, when_to_send, with_detail, added_by) values"
                    " (:i, :k, :l, :h, :a, :s, :p, :w, :d, :u)"
                ),
                {
                    "i": channel,
                    "k": kind,
                    "l": label.strip()[:60] or LABELS[kind],
                    "h": host,
                    "a": sealed,
                    "s": seal(secret, keys) if secret else None,
                    "p": project or None,
                    "w": when,
                    "d": detail,
                    "u": user,
                },
            )
            DomainStore.record(connection, f"added {LABELS[kind]} notifications", user)
        return {"channel_id": channel, "signing_secret": secret or None}

    def remove(self, channel: str, user: str) -> bool:
        with self.engine.begin() as connection:
            kind = connection.scalar(
                text("delete from notify_channels where channel_id = :i returning kind"), {"i": channel}
            )
            if kind:
                DomainStore.record(connection, f"removed {LABELS[kind]} notifications", user)
        return bool(kind)

    def try_out(self, channel: str) -> bool:
        """Queue a made-up message, so a person sees what will arrive."""
        body = {
            "verdict": "REAL",
            "component": "example_load",
            "cause": "This is a test message from Tracer. Nothing is wrong.",
            "confidence": "High",
            "project": "example",
            "environment": "test",
        }
        with self.engine.begin() as connection:
            if not connection.scalar(
                text("select 1 from notify_channels where channel_id = :i"), {"i": channel}
            ):
                return False
            connection.execute(
                text("insert into notices (channel_id, body) values (:i, cast(:b as jsonb))"),
                {"i": channel, "b": json.dumps(body)},
            )
        return True

    def claim(self) -> dict[str, Any] | None:
        """Take one waiting note. It comes back by itself if this process stops before it is sent."""
        with self.engine.begin() as connection:
            row = (
                connection.execute(
                    text(
                        "update notices n set attempts = attempts + 1, due_at = now() + make_interval(secs => 60)"
                        " from notify_channels c where c.channel_id = n.channel_id and n.notice_id ="
                        " (select notice_id from notices where status = 'waiting' and due_at <= now()"
                        " order by due_at for update skip locked limit 1)"
                        " returning n.notice_id, n.incident_id, n.body, n.attempts, c.kind, c.host,"
                        " c.sealed_address, c.sealed_secret, c.with_detail"
                    )
                )
                .mappings()
                .first()
            )
        return dict(row) if row else None

    async def post(self, note: dict[str, Any]) -> None:
        self.domains.require(note["host"])
        keys = self.settings.accepted("connection_key")
        base = self.settings.auth.public_url.rstrip("/")
        link = f"{base}/#/incidents/{note['incident_id']}" if note["incident_id"] else base
        content = json.dumps(SHAPES[note["kind"]](note["body"], link, note["with_detail"])).encode()
        headers = {"content-type": "application/json", "user-agent": "tracer"}
        if note["sealed_secret"]:
            stamp = str(int(time.time()))
            headers["x-tracer-timestamp"] = stamp
            headers["x-tracer-signature"] = signature(unseal(note["sealed_secret"], keys), stamp, content)
        response = await self.client.post(
            unseal(note["sealed_address"], keys), content=content, headers=headers
        )
        response.raise_for_status()

    async def send_next(self) -> bool:
        note = await asyncio.to_thread(self.claim)
        if note is None:
            return False
        problem, again = "", False
        try:
            await self.post(note)
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            problem, again = (
                f"the service answered with status {status}",
                status in {408, 429} or status >= 500,
            )
        except httpx.HTTPError:
            problem, again = "the service could not be reached", True
        except (HostRefused, SealError) as error:
            problem = str(error)
        again = again and note["attempts"] < MOST_ATTEMPTS
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "update notices set status = :s, problem = :p, sent_at = case when :ok then now() end,"
                    " due_at = now() + make_interval(secs => :w) where notice_id = :i"
                ),
                {
                    "ok": not problem,
                    "s": "waiting" if again else "failed" if problem else "sent",
                    "p": problem or None,
                    "w": FIRST_WAIT_S * 4 ** (note["attempts"] - 1),
                    "i": note["notice_id"],
                },
            )
        if problem:
            log.warning("notice_not_sent", notice=note["notice_id"], reason=problem, again=again)
        return True

    async def keep_sending(self, pause_s: float = 3.0) -> None:
        while True:
            try:
                busy = await self.send_next()
            except Exception as error:
                log.warning("notices_paused", reason=type(error).__name__)
                busy = False
            if not busy:
                await asyncio.sleep(pause_s)

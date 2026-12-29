import base64
import binascii
import hashlib
import hmac
import html
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs, quote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tracer.common.timeutil import iso, parse_ts

Row = dict[str, Any]
Headers = Mapping[str, str]
SIGNATURE_AGE = timedelta(minutes=5)
DELIVERY_AGE = timedelta(hours=48)
MAX_WORDS = 4000
MARKUP = re.compile(r"<[^>]{0,500}>")
MENTION = re.compile(r"<@[A-Z0-9]+(?:\|[^>]*)?>")
WRAPPED = re.compile(r"<(?:[!#][^>|]*\|)?((?:https?|mailto):[^>|]+|[^>|]+)(?:\|([^>]*))?>")


class ChannelError(Exception):
    pass


class NotAuthentic(Exception):
    pass


class NotAllowed(Exception):
    pass


class Unreadable(Exception):
    pass


@dataclass(frozen=True)
class Signal:
    event: str
    fired_at: str
    rule: str
    words: str
    link: str | None = None
    resource: dict[str, str] | None = None


@dataclass(frozen=True)
class Reading:
    signal: Signal | None = None
    reply: Row = field(default_factory=dict)
    replies: bool = False


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Resource(Strict):
    name: str = Field(min_length=1, max_length=200)
    type: str = Field(default="unknown", min_length=1, max_length=80)


class Channel(Strict):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    project: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")
    environment: str = Field(min_length=1, max_length=80)
    secret_files: tuple[Path, ...] = Field(min_length=1, max_length=2)

    def secrets(self) -> list[str]:
        found = []
        for path in self.secret_files:
            try:
                value = path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as error:
                raise ChannelError(f"{self.name}: a secret file could not be read") from error
            if not value:
                raise ChannelError(f"{self.name}: a secret file is empty")
            found.append(value)
        return found

    def signing_secret(self, headers: Headers, raw: bytes, now: datetime) -> str:
        matching = [s for s in self.secrets() if self.signed_by(s, headers, raw, now)]
        if not matching:
            raise NotAuthentic("the signature does not match")
        return matching[0]

    def signed_by(self, secret: str, headers: Headers, raw: bytes, now: datetime) -> bool:
        raise NotImplementedError

    def read(self, raw: bytes, content_type: str, now: datetime) -> Reading:
        raise NotImplementedError


def matches(expected: str, given: str) -> bool:
    return hmac.compare_digest(expected.encode(), given.encode())


def digest(secret: bytes, raw: bytes) -> bytes:
    return hmac.new(secret, raw, hashlib.sha256).digest()


def document(raw: bytes) -> Row:
    try:
        found = json.loads(raw)
    except ValueError as error:
        raise Unreadable("the message is not JSON") from error
    if not isinstance(found, dict):
        raise Unreadable("the message is not an object")
    return found


def part(row: Row, *names: str) -> Row:
    for name in names:
        found = row.get(name)
        row = found if isinstance(found, dict) else {}
    return row


def said(row: Row, name: str) -> str:
    value = row.get(name)
    return value.strip() if isinstance(value, str) else ""


def recent(stamp: str, now: datetime, age: timedelta) -> str:
    try:
        when = parse_ts(stamp)
    except ValueError as error:
        raise Unreadable("the message has no readable time") from error
    if not now - age <= when <= now + SIGNATURE_AGE:
        raise NotAllowed("the message is too old")
    return iso(when)


class PagerDutyChannel(Channel):
    provider: Literal["pagerduty"]
    services: dict[str, Resource] = Field(min_length=1)
    events: tuple[str, ...] = ("incident.triggered",)

    def signed_by(self, secret: str, headers: Headers, raw: bytes, now: datetime) -> bool:
        expected = "v1=" + digest(secret.encode(), raw).hex()
        given = [s.strip() for s in headers.get("x-pagerduty-signature", "").split(",")]
        return any([matches(expected, s) for s in given])

    def read(self, raw: bytes, content_type: str, now: datetime) -> Reading:
        event = part(document(raw), "event")
        kind, data = said(event, "event_type"), part(event, "data")
        if kind == "pagey.ping":
            return Reading()
        occurred = recent(said(event, "occurred_at"), now, DELIVERY_AGE)
        service = part(data, "service")
        resource = self.services.get(said(service, "id"))
        if resource is None:
            raise NotAllowed("this service is not connected")
        if kind not in self.events:
            return Reading()
        name = said(data, "id")
        if not name:
            raise Unreadable("the incident has no id")
        link = said(data, "html_url")
        host = urlsplit(link).hostname or ""
        return Reading(
            Signal(
                event=f"pagerduty:{name}",
                fired_at=recent(said(data, "created_at") or occurred, now, DELIVERY_AGE),
                rule="pagerduty_incident",
                words=said(data, "title")[:MAX_WORDS] or "PagerDuty incident",
                link=link if link.startswith("https://") and host.endswith(".pagerduty.com") else None,
                resource=resource.model_dump(),
            )
        )


def slack_words(text: str) -> str:
    plain = WRAPPED.sub(lambda m: m[2] or m[1], MENTION.sub("", text))
    return " ".join(html.unescape(plain).split())[:MAX_WORDS]


class SlackChannel(Channel):
    provider: Literal["slack"]
    team_id: str = Field(pattern=r"^[TE][A-Z0-9]{2,30}$")
    app_id: str = Field(pattern=r"^A[A-Z0-9]{2,30}$")
    channels: tuple[Annotated[str, Field(pattern=r"^[CG][A-Z0-9]{2,30}$")], ...] = Field(min_length=1)
    events: tuple[Literal["app_mention", "message"], ...] = ("app_mention",)
    workspace: str = Field(default="", pattern=r"^[a-z0-9\-]{0,60}$")

    def signed_by(self, secret: str, headers: Headers, raw: bytes, now: datetime) -> bool:
        stamp = headers.get("x-slack-request-timestamp", "")
        if not re.fullmatch(r"\d{9,11}", stamp):
            return False
        expected = "v0=" + digest(secret.encode(), f"v0:{stamp}:".encode() + raw).hex()
        fresh = abs(now.timestamp() - int(stamp)) <= SIGNATURE_AGE.total_seconds()
        return matches(expected, headers.get("x-slack-signature", "")) and fresh

    def check_place(self, team: str, app: str, channel: str) -> None:
        if team != self.team_id or app != self.app_id or channel not in self.channels:
            raise NotAllowed("this workspace, app or channel is not connected")

    def link_to(self, channel: str, stamp: str) -> str | None:
        if not self.workspace:
            return None
        return f"https://{self.workspace}.slack.com/archives/{channel}/p{stamp.replace('.', '')}"

    def read(self, raw: bytes, content_type: str, now: datetime) -> Reading:
        if content_type.startswith("application/x-www-form-urlencoded"):
            return self.command(raw, now)
        body = document(raw)
        if body.get("type") == "url_verification":
            return Reading(reply={"challenge": said(body, "challenge")[:200]})
        event = part(body, "event")
        if body.get("type") != "event_callback":
            return Reading()
        channel, stamp = said(event, "channel"), said(event, "ts")
        self.check_place(said(body, "team_id"), said(body, "api_app_id"), channel)
        edited = said(event, "subtype") not in {"", "bot_message"}
        reply = said(event, "thread_ts") not in {"", stamp}
        own = said(event, "app_id") == self.app_id
        if event.get("type") not in self.events or edited or reply or own:
            return Reading()
        if not re.fullmatch(r"\d{9,11}\.\d{1,9}", stamp):
            raise Unreadable("the message has no readable time")
        words = slack_words(said(event, "text"))
        if not words:
            return Reading()
        sent = iso(datetime.fromtimestamp(int(stamp.split(".")[0]), UTC))
        return Reading(
            Signal(
                event=f"slack:{channel}:{stamp}",
                fired_at=recent(sent, now, DELIVERY_AGE),
                rule="reported",
                words=words,
                link=self.link_to(channel, stamp),
            )
        )

    def command(self, raw: bytes, now: datetime) -> Reading:
        try:
            fields = {k: v[0] for k, v in parse_qs(raw.decode(), max_num_fields=60).items()}
        except (ValueError, UnicodeDecodeError) as error:
            raise Unreadable("the command is not readable") from error
        if "payload" in fields:
            raise NotAllowed("buttons and forms are not accepted; decisions are made in Tracer")
        self.check_place(
            fields.get("team_id", ""), fields.get("api_app_id", ""), fields.get("channel_id", "")
        )
        trigger, words = fields.get("trigger_id", ""), slack_words(fields.get("text", ""))
        if not trigger or not words:
            return Reading(
                reply={"response_type": "ephemeral", "text": "Describe the problem after the command."}
            )
        return Reading(
            Signal(event=f"slack:command:{trigger[:150]}", fired_at=iso(now), rule="reported", words=words),
            replies=True,
        )


class TeamsChannel(Channel):
    provider: Literal["teams"]
    tenant_id: str = Field(pattern=r"^[0-9a-fA-F\-]{36}$")
    channels: tuple[str, ...] = Field(min_length=1)

    def signed_by(self, secret: str, headers: Headers, raw: bytes, now: datetime) -> bool:
        try:
            key = base64.b64decode(secret, validate=True)
        except binascii.Error as error:
            raise ChannelError(f"{self.name}: the Teams security token is not base64") from error
        expected = "HMAC " + base64.b64encode(digest(key, raw)).decode()
        return matches(expected, headers.get("authorization", ""))

    def read(self, raw: bytes, content_type: str, now: datetime) -> Reading:
        body = document(raw)
        place = part(body, "channelData")
        channel = said(place, "teamsChannelId") or said(part(place, "channel"), "id")
        if (
            said(part(place, "tenant"), "id").lower() != self.tenant_id.lower()
            or channel not in self.channels
        ):
            raise NotAllowed("this tenant or channel is not connected")
        sent = recent(said(body, "timestamp"), now, SIGNATURE_AGE)
        if body.get("type") != "message" or body.get("value") is not None:
            raise NotAllowed("cards and forms are not accepted; decisions are made in Tracer")
        text = re.sub(r"(?is)<at>.*?</at>", "", said(body, "text"))
        words = " ".join(html.unescape(MARKUP.sub(" ", text)).split())[:MAX_WORDS]
        name = said(body, "id")
        if not name:
            raise Unreadable("the message has no id")
        if not words:
            return Reading(reply={"type": "message", "text": "Describe the problem after the mention."})
        return Reading(
            Signal(
                event=f"teams:{channel}:{name}"[:200],
                fired_at=sent,
                rule="reported",
                words=words,
                link=f"https://teams.microsoft.com/l/message/{quote(channel, safe='')}/{quote(name, safe='')}",
            ),
            replies=True,
        )


AnyChannel = Annotated[PagerDutyChannel | SlackChannel | TeamsChannel, Field(discriminator="provider")]


class Channels(Strict):
    channels: tuple[AnyChannel, ...] = ()

    def named(self, name: str) -> PagerDutyChannel | SlackChannel | TeamsChannel | None:
        return next((c for c in self.channels if c.name == name), None)


def load_channels(path: Path | None) -> Channels:
    if path is None:
        return Channels()
    try:
        found = Channels.model_validate(tomllib.loads(path.read_text()))
    except (OSError, UnicodeDecodeError) as error:
        raise ChannelError(f"the intake registry could not be opened ({type(error).__name__})") from error
    except tomllib.TOMLDecodeError as error:
        raise ChannelError("the intake registry is not valid TOML") from error
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors())
        raise ChannelError(f"the intake registry is not valid: {problems}") from error
    names = [c.name for c in found.channels]
    if len(names) != len(set(names)):
        raise ChannelError("two intake channels share a name")
    for channel in found.channels:
        channel.secrets()
    return found

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

from tracer.common.sealing import SealError, seal, unseal
from tracer.common.settings import Settings


@dataclass(frozen=True)
class Connection:
    connection_id: str
    label: str
    hosts: tuple[str, ...]
    purpose: str
    sends: str
    allowed: bool = False
    keyed: bool = False
    key_url: str = ""
    agent: bool = False


CONNECTIONS = (
    Connection(
        "model_downloads",
        "Model downloads",
        ("registry.ollama.ai",),
        "Ollama downloads the open models that you choose.",
        "Only the name of the model.",
        allowed=True,
    ),
    Connection(
        "model_search",
        "Model search",
        ("ollama.com", "huggingface.co"),
        "Looks up models beyond the curated list.",
        "Only the words you search for.",
        allowed=True,
    ),
    Connection(
        "anthropic",
        "Claude",
        ("api.anthropic.com",),
        "Answers with a Claude model from Anthropic.",
        "Masked evidence and findings of each new investigation.",
        keyed=True,
        key_url="https://platform.claude.com/settings/keys",
    ),
    Connection(
        "openai",
        "OpenAI",
        ("api.openai.com",),
        "Answers with a GPT or Codex model from OpenAI.",
        "Masked evidence and findings of each new investigation.",
        keyed=True,
        key_url="https://platform.openai.com/api-keys",
    ),
    Connection(
        "claude_code",
        "Claude Code",
        ("api.anthropic.com",),
        "Answers with the Claude Code you have installed, using its own sign-in.",
        "Masked evidence and findings of each new investigation.",
        agent=True,
    ),
    Connection(
        "codex",
        "Codex",
        ("chatgpt.com", "api.openai.com"),
        "Answers with the Codex you have installed, using its own sign-in.",
        "Masked evidence and findings of each new investigation.",
        agent=True,
    ),
    Connection(
        "ollama_cloud",
        "Ollama Cloud",
        ("ollama.com",),
        "Answers with a large open model that Ollama hosts.",
        "Masked evidence and findings of each new investigation.",
        keyed=True,
        key_url="https://ollama.com/settings/keys",
    ),
)
BY_ID = {c.connection_id: c for c in CONNECTIONS}
ONLINE = tuple(c.connection_id for c in CONNECTIONS if c.keyed)
AGENT_IDS = tuple(c.connection_id for c in CONNECTIONS if c.agent)


class NotAllowed(Exception):
    pass


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class ConnectionStore:
    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings

    def rows(self) -> dict[str, dict[str, Any]]:
        with self.engine.connect() as connection:
            found = connection.execute(
                text(
                    "select connection_id, allowed, sealed_key, key_hint, updated_by, updated_at from connections"
                )
            ).mappings()
            return {str(row["connection_id"]): dict(row) for row in found}

    def blocked(self, connection_id: str) -> str:
        if self.settings.offline:
            return "This system is in offline mode, so every outside connection is off."
        item = BY_ID[connection_id]
        if (item.keyed or item.agent) and self.settings.locked:
            return "The model is pinned for evaluation, so online models are off."
        if item.agent and not self.settings.manager.agents:
            return f"{item.label} can only be used when Tracer runs as an app on your own computer."
        if BY_ID[connection_id].keyed and not self.settings.online.available:
            return "Online models are not part of this installation."
        return ""

    def allowed(self, connection_id: str) -> bool:
        if self.blocked(connection_id):
            return False
        row = self.rows().get(connection_id)
        return bool(row["allowed"]) if row else BY_ID[connection_id].allowed

    def require(self, connection_id: str) -> None:
        if not self.allowed(connection_id):
            reason = self.blocked(connection_id)
            raise NotAllowed(
                reason
                or f"The connection “{BY_ID[connection_id].label}” is not allowed. Turn it on in Settings."
            )

    def key(self, connection_id: str) -> str:
        self.require(connection_id)
        sealed = (self.rows().get(connection_id) or {}).get("sealed_key")
        if not sealed:
            raise NotAllowed(f"No key is saved for {BY_ID[connection_id].label}.")
        try:
            return unseal(str(sealed), self.settings.accepted("connection_key"))
        except SealError as error:
            raise NotAllowed(str(error)) from error

    def listing(self) -> list[dict[str, Any]]:
        rows = self.rows()
        listed = []
        for item in CONNECTIONS:
            row = rows.get(item.connection_id) or {}
            blocked = self.blocked(item.connection_id)
            listed.append(
                {
                    "connection_id": item.connection_id,
                    "label": item.label,
                    "hosts": list(item.hosts),
                    "purpose": item.purpose,
                    "sends": item.sends,
                    "needs_key": item.keyed,
                    "agent": item.agent,
                    "key_url": item.key_url or None,
                    "key_hint": row.get("key_hint"),
                    "allowed": not blocked and bool(row.get("allowed", item.allowed)),
                    "blocked": blocked or None,
                    "updated_by": row.get("updated_by"),
                    "updated_at": iso(row.get("updated_at")),
                }
            )
        return listed

    def record(self, connection_id: str, action: str, user: str, **values: Any) -> None:
        item = BY_ID[connection_id]
        row = {"allowed": item.allowed, "sealed_key": None, "key_hint": None}
        row |= {k: v for k, v in (self.rows().get(connection_id) or {}).items() if k in row}
        row |= values
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "insert into connections (connection_id, allowed, sealed_key, key_hint, updated_by)"
                    " values (:i, :a, :s, :h, :u) on conflict (connection_id) do update set"
                    " allowed = excluded.allowed, sealed_key = excluded.sealed_key, key_hint = excluded.key_hint,"
                    " updated_by = excluded.updated_by, updated_at = now()"
                ),
                {
                    "i": connection_id,
                    "a": row["allowed"],
                    "s": row["sealed_key"],
                    "h": row["key_hint"],
                    "u": user,
                },
            )
            connection.execute(
                text("insert into connection_events (connection_id, action, actor) values (:i, :a, :u)"),
                {"i": connection_id, "a": action, "u": user},
            )

    def allow(self, connection_id: str, allowed: bool, user: str) -> None:
        if allowed and (reason := self.blocked(connection_id)):
            raise NotAllowed(reason)
        self.record(connection_id, "allowed" if allowed else "stopped", user, allowed=allowed)

    def save_key(self, connection_id: str, key: str, user: str) -> None:
        sealed = seal(key, self.settings.accepted("connection_key"))
        self.record(connection_id, "key saved", user, sealed_key=sealed, key_hint=key[-4:])

    def forget_key(self, connection_id: str, user: str) -> None:
        self.record(connection_id, "key removed", user, sealed_key=None, key_hint=None)

    def events(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                text(
                    "select connection_id, action, actor, created_at from connection_events"
                    " order by event_id desc limit :n"
                ),
                {"n": limit},
            ).all()
        return [
            {
                "connection_id": row[0],
                "label": BY_ID[row[0]].label if row[0] in BY_ID else "Network access",
                "action": row[1],
                "actor": row[2],
                "at": iso(row[3]),
            }
            for row in rows
        ]

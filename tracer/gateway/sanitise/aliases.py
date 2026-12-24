import hashlib
from typing import Protocol

from sqlalchemy import Engine, text


class AliasStore(Protocol):
    def alias(self, incident_id: str, kind: str, value: str) -> str: ...


def value_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class MemoryAliasStore:
    def __init__(self) -> None:
        self.numbers: dict[tuple[str, str], dict[str, int]] = {}

    def alias(self, incident_id: str, kind: str, value: str) -> str:
        bucket = self.numbers.setdefault((incident_id, kind), {})
        digest = value_hash(value)
        bucket.setdefault(digest, len(bucket) + 1)
        return f"[{kind}-{bucket[digest]}]"


class DbAliasStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.memo: dict[tuple[str, str, str], str] = {}

    def alias(self, incident_id: str, kind: str, value: str) -> str:
        digest = value_hash(value)
        key = (incident_id, kind, digest)
        if key in self.memo:
            return self.memo[key]
        with self.engine.begin() as connection:
            connection.execute(
                text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"alias:{incident_id}:{kind}"}
            )
            row = connection.execute(
                text("select n from aliases where incident_id = :i and kind = :k and value_hash = :h"),
                {"i": incident_id, "k": kind, "h": digest},
            ).first()
            if row is None:
                number = connection.execute(
                    text("select coalesce(max(n), 0) + 1 from aliases where incident_id = :i and kind = :k"),
                    {"i": incident_id, "k": kind},
                ).scalar_one()
                connection.execute(
                    text("insert into aliases (incident_id, kind, value_hash, n) values (:i, :k, :h, :n)"),
                    {"i": incident_id, "k": kind, "h": digest, "n": number},
                )
            else:
                number = row[0]
        self.memo[key] = f"[{kind}-{number}]"
        return self.memo[key]

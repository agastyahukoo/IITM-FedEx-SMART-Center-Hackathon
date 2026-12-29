import json
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

from tracer.manager.verify import Verification


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class Store:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def save_verification(self, result: Verification, user: str) -> str:
        verification_id = f"ver_{secrets.token_hex(6)}"
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "insert into model_verifications (verification_id, model_name, digest, passed, checks,"
                    " tokens_per_second, ollama_version, created_by) values (:i, :n, :d, :p, cast(:c as jsonb),"
                    " :t, :v, :u)"
                ),
                {
                    "i": verification_id,
                    "n": result.name,
                    "d": result.digest,
                    "p": result.passed,
                    "c": json.dumps([vars(check) for check in result.checks]),
                    "t": result.tokens_per_second,
                    "v": result.ollama_version,
                    "u": user,
                },
            )
        return verification_id

    def verifications(self) -> dict[tuple[str, str], dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                text(
                    "select distinct on (model_name, digest) verification_id, model_name, digest, passed,"
                    " tokens_per_second, created_at from model_verifications"
                    " order by model_name, digest, created_at desc"
                )
            ).all()
        return {
            (row[1], row[2]): {
                "verification_id": row[0],
                "passed": row[3],
                "tokens_per_second": row[4],
                "verified_at": iso(row[5]),
            }
            for row in rows
        }

    def latest_passed(self, name: str, digest: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                text(
                    "select verification_id, tokens_per_second, ollama_version, created_at, passed"
                    " from model_verifications where model_name = :n and digest = :d"
                    " order by created_at desc limit 1"
                ),
                {"n": name, "d": digest},
            ).first()
        if row is None or not row[4]:
            return None
        return {
            "verification_id": row[0],
            "tokens_per_second": row[1],
            "ollama_version": row[2],
            "verified_at": row[3],
        }

    def activate(
        self,
        name: str,
        digest: str,
        verification: dict[str, Any],
        family: str | None,
        licence: str | None,
        user: str,
        provider: str = "ollama",
    ) -> dict[str, Any]:
        profile_id = f"prof_{secrets.token_hex(6)}"
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "insert into model_profiles (profile_id, model_name, digest, ollama_version, verification_id,"
                    " family, licence, tokens_per_second, verified_at, created_by, provider) values (:p, :n, :d, :v,"
                    " :i, :f, :l, :t, :a, :u, :w)"
                ),
                {
                    "p": profile_id,
                    "n": name,
                    "d": digest,
                    "v": verification["ollama_version"],
                    "i": verification["verification_id"],
                    "f": family,
                    "l": licence,
                    "t": verification["tokens_per_second"],
                    "a": verification["verified_at"],
                    "u": user,
                    "w": provider,
                },
            )
            connection.execute(
                text(
                    "insert into active_model (singleton, profile_id) values (true, :p)"
                    " on conflict (singleton) do update set profile_id = excluded.profile_id, updated_at = now()"
                ),
                {"p": profile_id},
            )
        active = self.active()
        assert active is not None
        return active

    def active(self) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                text(
                    "select p.profile_id, p.model_name, p.digest, p.ollama_version, p.tokens_per_second,"
                    " p.verified_at, p.family, p.licence, a.updated_at, p.provider from active_model a"
                    " join model_profiles p using (profile_id)"
                )
            ).first()
        if row is None:
            return None
        return {
            "profile_id": row[0],
            "name": row[1],
            "digest": row[2],
            "ollama_version": row[3],
            "tokens_per_second": row[4],
            "verified_at": iso(row[5]),
            "family": row[6],
            "licence": row[7],
            "activated_at": iso(row[8]),
            "provider": row[9],
        }

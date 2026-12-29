import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

USERNAME = re.compile(r"^[a-z0-9][a-z0-9._@+-]{2,99}$")
NO_PASSWORD = "!"


class AccountConflict(Exception):
    pass


@dataclass(frozen=True)
class Account:
    reviewer_id: str
    username: str
    role: str
    active: bool
    issuer: str | None
    subject: str | None
    created_at: datetime | None


FIELDS = (
    "select r.reviewer_id, r.username, r.role, r.disabled_at is null, i.issuer, i.subject, i.created_at"
    " from reviewers r left join identities i using (reviewer_id)"
)


def record_event(
    connection: Connection, actor: str, action: str, reviewer_id: str, detail: dict[str, Any] | None = None
) -> None:
    connection.execute(
        text(
            "insert into account_events (actor, action, reviewer_id, detail)"
            " values (:a, :w, :r, cast(:d as jsonb))"
        ),
        {"a": actor[:120], "w": action, "r": reviewer_id, "d": json.dumps(detail or {})},
    )


def find_accounts(connection: Connection, where: str = "", **values: Any) -> list[Account]:
    rows = connection.execute(text(f"{FIELDS} {where} order by r.username"), values).all()
    return [Account(*row) for row in rows]


def by_identity(connection: Connection, issuer: str, subject: str) -> Account | None:
    found = find_accounts(connection, "where i.issuer = :issuer and i.subject = :s", issuer=issuer, s=subject)
    return found[0] if found else None


def by_username(connection: Connection, username: str) -> Account | None:
    found = find_accounts(connection, "where r.username = :u", u=username)
    return found[0] if found else None


def by_id(connection: Connection, reviewer_id: str) -> Account | None:
    found = find_accounts(connection, "where r.reviewer_id = :r", r=reviewer_id)
    return found[0] if found else None


def suggested_username(claimed: Any, subject: str) -> str:
    name = str(claimed or "").strip().lower()
    return name if USERNAME.fullmatch(name) else f"sso-{secrets.token_hex(4)}-{len(subject)}"


def create_federated(
    connection: Connection, issuer: str, subject: str, username: str, actor: str, active: bool = True
) -> Account:
    if not USERNAME.fullmatch(username):
        raise ValueError("use 3 to 100 lowercase letters, digits or . _ @ + - characters")
    reviewer_id = f"rv_{secrets.token_hex(6)}"
    try:
        with connection.begin_nested():
            connection.execute(
                text(
                    "insert into reviewers (reviewer_id, username, password_hash, role)"
                    " values (:r, :u, :p, 'reviewer')"
                ),
                {"r": reviewer_id, "u": username, "p": NO_PASSWORD},
            )
            connection.execute(
                text("insert into identities (issuer, subject, reviewer_id) values (:i, :s, :r)"),
                {"i": issuer, "s": subject, "r": reviewer_id},
            )
    except IntegrityError as error:
        raise AccountConflict("that account already exists") from error
    record_event(connection, actor, "created", reviewer_id, {"issuer": issuer})
    if not active:
        set_active(connection, reviewer_id, False, actor)
    created = by_id(connection, reviewer_id)
    assert created is not None
    return created


def set_active(connection: Connection, reviewer_id: str, active: bool, actor: str) -> bool:
    changed = connection.execute(
        text(
            "update reviewers set disabled_at = case when :a then null else now() end"
            " where reviewer_id = :r and (disabled_at is null) <> :a"
        ),
        {"a": active, "r": reviewer_id},
    ).rowcount
    if not active:
        connection.execute(text("delete from sessions where reviewer_id = :r"), {"r": reviewer_id})
    if changed:
        record_event(connection, actor, "enabled" if active else "disabled", reviewer_id)
    return bool(changed)


def rename(connection: Connection, account: Account, username: str, actor: str) -> None:
    if username == account.username:
        return
    if not USERNAME.fullmatch(username):
        raise ValueError("use 3 to 100 lowercase letters, digits or . _ @ + - characters")
    try:
        with connection.begin_nested():
            connection.execute(
                text("update reviewers set username = :u where reviewer_id = :r"),
                {"u": username, "r": account.reviewer_id},
            )
    except IntegrityError as error:
        raise AccountConflict("that username is taken") from error
    record_event(connection, actor, "renamed", account.reviewer_id)

import json
import os
from pathlib import Path
from typing import Any

from alembic.config import Config
from sqlalchemy import Connection, Engine, text

from alembic import command
from tracer.api.deps import bootstrap_accounts, ensure_reviewer
from tracer.common.secret_files import secret_from_environment
from tracer.common.settings import get_settings
from tracer.db.engine import make_engine
from tracer.db.roles import role_passwords


class SchemaMissing(RuntimeError):
    pass


def tables_in(connection: Connection) -> set[str]:
    return set(connection.scalars(text("select tablename from pg_tables where schemaname = 'public'")))


def revision_of(connection: Connection) -> str:
    if "alembic_version" not in tables_in(connection):
        raise SchemaMissing("this database holds no Tracer schema")
    return str(connection.scalar(text("select version_num from alembic_version")))


def migrations(root: Path = Path(".")) -> Config:
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    return config


def migrator_url() -> str:
    return os.environ.get("TRACER_MIGRATE_URL") or get_settings().db.migrator_url.get_secret_value()


def set_passwords(connection: Connection) -> None:
    held = role_passwords()
    if retention := secret_from_environment("TRACER_PASSWORD_APP_RETENTION"):
        held["app_retention"] = retention
    for role, password in held.items():
        statement = connection.scalar(
            text("select format('alter role %I login password %L', cast(:r as text), cast(:p as text))"),
            {"r": role, "p": password},
        )
        connection.exec_driver_sql(str(statement).replace("%", "%%"))


def migrate(engine: Engine) -> dict[str, Any]:
    command.upgrade(migrations(), "head")
    with engine.begin() as connection:
        set_passwords(connection)
        revision = revision_of(connection)
    accounts = bootstrap_accounts()
    for username, password, role in accounts:
        ensure_reviewer(engine, username, password, role)
    return {"revision": revision, "accounts_checked": len(accounts)}


def main() -> None:
    engine = make_engine(migrator_url())
    try:
        print(json.dumps(migrate(engine), indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

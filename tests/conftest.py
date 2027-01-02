import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text

from tests.repair_kit import Lab

os.environ.setdefault("TRACER_MODEL__USE", "full")


def password(user: str) -> str:
    return os.environ.get(f"TRACER_PASSWORD_{user.upper()}", user)


ADMIN_URL = os.environ.get(
    "TRACER_TEST_ADMIN_URL", f"postgresql+psycopg://migrator:{password('migrator')}@localhost/postgres"
)
DB_NAME = os.environ.get("TRACER_TEST_DB", "tracer_pytest")
MIGRATION_LOCK = 7270117
ROOT = Path(__file__).resolve().parent.parent


def url_for(user: str) -> str:
    return f"postgresql+psycopg://{user}:{password(user)}@localhost/{DB_NAME}"


@pytest.fixture(scope="session")
def database() -> Iterator[str]:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"drop database if exists {DB_NAME} with (force)"))
        connection.execute(text(f"create database {DB_NAME}"))
    env = {**os.environ, "TRACER_MIGRATE_URL": url_for("migrator")}
    with admin.connect() as connection:
        connection.execute(text("select pg_advisory_lock(:key)"), {"key": MIGRATION_LOCK})
        try:
            subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True
            )
        finally:
            connection.execute(text("select pg_advisory_unlock(:key)"), {"key": MIGRATION_LOCK})
    yield DB_NAME
    admin.dispose()


@pytest.fixture(scope="session")
def migrator_engine(database: str) -> Engine:
    return create_engine(url_for("migrator"))


@pytest.fixture(scope="session")
def api_db(database: str) -> Engine:
    return create_engine(url_for("app_api"))


@pytest.fixture(scope="session")
def worker_db(database: str) -> Engine:
    return create_engine(url_for("app_worker"))


@pytest.fixture(scope="session")
def gateway_db(database: str) -> Engine:
    return create_engine(url_for("app_gateway"))


@pytest.fixture(scope="session")
def models_db(database: str) -> Engine:
    return create_engine(url_for("app_models"))


@pytest.fixture
def lab(tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine) -> Lab:
    return Lab(tmp_path, migrator_engine, gateway_db, worker_db)

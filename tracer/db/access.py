from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import Connection, Engine, event, text

from tracer.common.settings import Settings

Scope = tuple[str, str, str, str, str]
scope: ContextVar[Scope | None] = ContextVar("tracer_scope", default=None)


@event.listens_for(Engine, "begin")
def bind_scope(connection: Connection) -> None:
    bound = connection.get_execution_options().get("tracer_scope") or scope.get()
    if bound is not None and connection.dialect.name == "postgresql":
        connection.exec_driver_sql(
            "select set_config('tracer.session', %s, true), set_config('tracer.run', %s, true), "
            "set_config('tracer.run_lease', %s, true), set_config('tracer.intake_project', %s, true), "
            "set_config('tracer.intake_key', %s, true)",
            bound,
        )


def as_session(engine: Engine, token: str) -> Engine:
    return engine.execution_options(tracer_scope=(token, "", "", "", ""))


def as_run(engine: Engine, run_id: str, lease: str) -> Engine:
    return engine.execution_options(tracer_scope=("", run_id, lease, "", ""))


def as_intake(engine: Engine, project: str, key: str) -> Engine:
    return engine.execution_options(tracer_scope=("", "", "", project, key))


@contextmanager
def gateway_scope(run_id: str, lease: str) -> Iterator[None]:
    token = scope.set(("", run_id, lease, "", ""))
    try:
        yield
    finally:
        scope.reset(token)


@contextmanager
def intake_scope(project: str, key: str) -> Iterator[None]:
    token = scope.set(("", "", "", project, key))
    try:
        yield
    finally:
        scope.reset(token)


def intake_key(engine: Engine, settings: Settings, project: str) -> str:
    held = settings.accepted("webhook_secret")
    for key in held[:-1]:
        with as_intake(engine, project, key).connect() as connection:
            if connection.scalar(text("select tracer_intake_allowed(:p)"), {"p": project}):
                return key
    return held[-1]


def project_allowed(connection: Connection, project: str, action: str) -> bool:
    return bool(
        connection.scalar(
            text("select tracer_project_allowed(:project, :action)"),
            {
                "project": project,
                "action": action,
            },
        )
    )

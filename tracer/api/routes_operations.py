import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from tracer.api.deps import Principal, get_engine, get_settings_dep, require_admin_reader
from tracer.common.settings import Settings
from tracer.db.health import memory_mb, operations, schema_problem

router = APIRouter()
Engines = Annotated[Engine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings_dep)]
AdminRead = Annotated[Principal, Depends(require_admin_reader)]
Hours = Annotated[int, Query(ge=1, le=720)]
QUANTILES = ("0.5", "0.95", "0.99")


@router.get("/readyz")
def readyz(engine: Engines) -> JSONResponse:
    try:
        failed = ["schema"] if schema_problem(engine) else []
    except SQLAlchemyError:
        failed = ["database"]
    return JSONResponse(
        {"status": "unready" if failed else "ready", "failed": failed}, 503 if failed else 200
    )


@router.get("/operations")
def read_operations(engine: Engines, principal: AdminRead, hours: Hours = 24) -> dict[str, Any]:
    return operations(engine, hours) | {"api_memory_mb": memory_mb()}


def lines_of(told: dict[str, Any]) -> list[str]:
    queue, runs, reads, model = told["queue"], told["runs"], told["reads"], told["model"]
    single = {
        "tracer_queue_depth": queue["queued"],
        "tracer_runs_active": queue["running"],
        "tracer_runs_stalled": queue["stalled"],
        "tracer_queue_oldest_seconds": queue["oldest_queued_s"],
        "tracer_window_runs_completed": runs["completed"],
        "tracer_window_runs_failed": runs["failed"],
        "tracer_window_runs_resumed": runs["resumed"],
        "tracer_window_runs_budget_limited": told["budget_limited_runs"],
        "tracer_window_runs_degraded": told["degraded_runs"],
        "tracer_window_source_attempts": reads["attempts"],
        "tracer_window_source_cache_hits": reads["cache_hits"],
        "tracer_window_source_retries": reads["retries"],
        "tracer_window_model_calls": model["calls"],
        "tracer_window_model_calls_failed": model["failed"],
        "tracer_window_model_calls_invalid": model["invalid"],
        "tracer_window_model_input_tokens": model["input_tokens"],
        "tracer_window_model_output_tokens": model["output_tokens"],
        "tracer_api_memory_megabytes": memory_mb(),
    }
    spread = {
        "tracer_window_queue_wait_seconds": runs["queue_wait_s"],
        "tracer_window_execution_seconds": runs["execution_s"],
        "tracer_window_source_latency_milliseconds": reads["latency_ms"],
        "tracer_window_model_latency_milliseconds": model["latency_ms"],
        "tracer_window_calls_per_incident": told["calls_per_incident"]["calls"],
    }
    lines = [line for name, value in single.items() for line in (f"# TYPE {name} gauge", f"{name} {value}")]
    for name, values in spread.items():
        if values is None:
            continue
        lines.append(f"# TYPE {name} gauge")
        lines += [
            f'{name}{{quantile="{q}"}} {value}'
            for q, value in zip(QUANTILES, values, strict=True)
            if value is not None
        ]
    lines.append("# TYPE tracer_window_source_reads gauge")
    lines += [
        f'tracer_window_source_reads{{outcome="{o}"}} {n}' for o, n in sorted(reads["outcomes"].items())
    ]
    lines.append("# TYPE tracer_service_seen_seconds gauge")
    lines += [
        f'tracer_service_seen_seconds{{service="{s["service"]}",instance="{s["instance"]}"}} {s["seen_s"]}'
        for s in told["services"]
    ]
    lines.append("# TYPE tracer_service_memory_megabytes gauge")
    lines += [
        f'tracer_service_memory_megabytes{{service="{s["service"]}",instance="{s["instance"]}"}}'
        f" {s['detail']['memory_mb']}"
        for s in told["services"]
        if isinstance(s["detail"].get("memory_mb"), int | float)
    ]
    return lines


@router.get("/metrics")
def metrics(
    engine: Engines,
    settings: Config,
    authorization: Annotated[str | None, Header()] = None,
    hours: Hours = 1,
) -> PlainTextResponse:
    token = settings.metrics_token.get_secret_value()
    if not token:
        raise HTTPException(status_code=404, detail="metrics are not enabled")
    if not hmac.compare_digest((authorization or "").encode(), f"Bearer {token}".encode()):
        raise HTTPException(status_code=401, detail="unauthorised")
    return PlainTextResponse(
        "\n".join(lines_of(operations(engine, hours))) + "\n", media_type="text/plain; version=0.0.4"
    )

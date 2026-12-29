import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from tracer.common.settings import Settings
from tracer.domain.evidence import GatewayRequest, TimeWindow
from tracer.gateway.catalog import CAPABILITIES, SENSITIVE_PARAMETER_KEYS

BASELINES = frozenset({"metrics.query", "runs.list"})
FORBIDDEN_VALUE = re.compile(r"(?i)(://|\\|\.\./|^/|\bprojects?/|[;|&$`])")
SAFE_PARAMETER = re.compile(r"^[A-Za-z0-9._:\-]{1,64}$")


SCOPE_FIELDS = ("project", "environment")
UNKNOWN_SCOPE = {"", "unknown", "none", "null", "unspecified"}


def scope_name(value: object, aliases: dict[str, str]) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip().casefold()
    target = aliases.get(name, name).strip().casefold()
    return None if target in UNKNOWN_SCOPE else target


@dataclass(frozen=True)
class SourceScope:
    project: str | None = None
    environment: str | None = None

    @classmethod
    def bind(cls, values: dict[str, Any], aliases: dict[str, dict[str, str]]) -> "SourceScope":
        return cls(*(scope_name(values.get(key), aliases.get(key, {})) for key in SCOPE_FIELDS))

    def mixed_dimensions(
        self, rows: Iterable[dict[str, Any]], aliases: dict[str, dict[str, str]]
    ) -> set[str]:
        return {
            key
            for row in rows
            for key in SCOPE_FIELDS
            if (declared := scope_name(row.get(key), aliases.get(key, {}))) is not None
            and declared != getattr(self, key)
        }

    def exclusion(
        self, values: dict[str, Any], aliases: dict[str, dict[str, str]], mixed: set[str] | None = None
    ) -> str | None:
        for key in SCOPE_FIELDS:
            trusted = getattr(self, key)
            raw = values.get(key)
            if raw is None:
                if mixed and key in mixed:
                    return f"{key} missing in a mixed source"
                continue
            declared = scope_name(raw, aliases.get(key, {}))
            if (
                trusted is None
                and declared is None
                and isinstance(raw, str)
                and raw.strip().casefold() in UNKNOWN_SCOPE
                and (not mixed or key not in mixed)
            ):
                continue
            if trusted is None or declared is None:
                return f"{key} could not be verified"
            if declared != trusted:
                return f"{key} differs from the mounted source scope"
        return None


class PolicyDenied(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class RunScope:
    run_id: str
    incident_id: str
    status: str
    data_cutoff: datetime
    deadline: datetime | None
    bundle_handle: str | None = None
    snapshot: str = ""


@dataclass(frozen=True)
class HandleScope:
    handle: str
    incident_id: str
    resource_type: str
    bundle_handle: str | None = None
    snapshot: str | None = None


def check_scope(
    request: GatewayRequest,
    run: RunScope | None,
    handle: HandleScope | None,
    attempts_used: int,
    settings: Settings,
    now: datetime,
) -> TimeWindow:
    capability = CAPABILITIES.get(request.capability)
    if capability is None:
        raise PolicyDenied(f"capability {request.capability!r} is not in the catalogue")
    if run is None or run.incident_id != request.incident_id:
        raise PolicyDenied("run does not belong to this incident")
    if run.status != "running":
        raise PolicyDenied(f"run is {run.status}, reads are only served to running runs")
    if run.deadline is not None and now >= run.deadline - timedelta(seconds=settings.budget.reserve_s):
        raise PolicyDenied("deadline reserve reached: no new reads")
    if handle is None or handle.incident_id != request.incident_id:
        raise PolicyDenied("resource handle does not exist for this incident")
    if handle.bundle_handle != run.bundle_handle:
        raise PolicyDenied("resource handle belongs to the snapshot of another run")
    if handle.snapshot is not None and handle.snapshot != run.snapshot:
        raise PolicyDenied("the files of this snapshot changed after the resource handle was issued")
    if handle.resource_type not in capability.resource_types:
        raise PolicyDenied(f"resource type {handle.resource_type!r} is not allowed for {capability.name}")
    usual = settings.gateway.max_lookback_h
    furthest = usual
    if request.capability == "incidents.search":
        usual = furthest = settings.gateway.history_lookback_h
    elif request.capability in BASELINES:
        furthest = max(usual, settings.gateway.baseline_lookback_h)
    earliest = run.data_cutoff - timedelta(hours=furthest)
    window = request.time_window or TimeWindow(
        start=run.data_cutoff - timedelta(hours=usual), end=run.data_cutoff
    )
    if window.end > run.data_cutoff:
        raise PolicyDenied("time window extends past the data cutoff")
    if window.start < earliest:
        raise PolicyDenied("time window exceeds the maximum lookback")
    if window.start >= window.end:
        raise PolicyDenied("time window is empty or reversed")
    cap = min(capability.limit_cap, settings.gateway.limit_cap)
    if not 1 <= request.limit <= cap:
        raise PolicyDenied(f"limit must be between 1 and {cap}")
    if attempts_used >= settings.budget.source_attempts:
        raise PolicyDenied("source attempt budget exhausted")
    check_parameters(request.parameters, capability.parameters)
    if request.known_revision is not None and not SAFE_PARAMETER.match(request.known_revision):
        raise PolicyDenied("revision contains unsafe characters")
    return window


def check_parameters(parameters: dict[str, Any], allowed: dict[str, str]) -> None:
    for key, value in parameters.items():
        if key.lower() in SENSITIVE_PARAMETER_KEYS:
            raise PolicyDenied(f"parameter {key!r} may not be supplied by the caller")
        if key not in allowed:
            raise PolicyDenied(f"parameter {key!r} is not accepted by this capability")
        kind = allowed[key]
        if kind == "int" and (
            not isinstance(value, int) or isinstance(value, bool) or not 0 < value < 100000
        ):
            raise PolicyDenied(f"parameter {key!r} must be a positive integer")
        if kind == "str" and (
            not isinstance(value, str) or FORBIDDEN_VALUE.search(value) or not SAFE_PARAMETER.match(value)
        ):
            raise PolicyDenied(f"parameter {key!r} has an unsafe value")

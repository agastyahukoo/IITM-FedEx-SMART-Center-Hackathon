import math
from collections.abc import Callable
from typing import Any

from tracer.common.readings import OUTCOMES, outcome, timestamp

LARGEST = 2**53
Shapes = dict[str, list[str]]


def as_number(value: Any) -> Any:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
        value = int(value) if math.isfinite(value) and value.is_integer() else value
    return value if isinstance(value, int | float) and safe_number(value) else None


def as_time(value: Any) -> Any:
    if isinstance(value, str) and value.strip():
        return value if timestamp(value) else None
    return timestamp(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def as_text(value: Any) -> Any:
    if isinstance(value, str):
        return value if value.strip() else None
    return str(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def safe_number(value: float) -> bool:
    return math.isfinite(value) and abs(value) < LARGEST


def unsafe(value: Any) -> bool:
    if isinstance(value, dict):
        return any(unsafe(v) for v in value.values())
    if isinstance(value, list):
        return any(unsafe(v) for v in value)
    return isinstance(value, float | int) and not isinstance(value, bool) and not safe_number(value)


def setting(value: Any) -> Any:
    return str(value).lower() if isinstance(value, bool) else value


READERS: dict[str, Callable[[Any], Any]] = {
    "number": as_number,
    "time": as_time,
    "text": as_text,
    "list": lambda v: v if isinstance(v, list) else None,
    "object": lambda v: v if isinstance(v, dict) else None,
    "flag": lambda v: v if isinstance(v, bool) else None,
    "setting": setting,
}


def tidy(source: dict[str, Any], row: dict[str, Any], shapes: Shapes, where: str) -> tuple[Any, list[str]]:
    clean, notes = dict(row), []
    kinds = {field: kind for kind, fields in shapes.items() for field in fields}
    for field in [f for f in source["allow"] if f in clean and clean[f] is not None]:
        value = clean[field]
        kind = None if field in source.get("free", []) else kinds.get(field)
        read = value if kind is None else READERS[kind](value)
        if read is None or unsafe(read):
            clean.pop(field)
            if value not in ("", [], {}):
                notes.append(f"{where}: {field} is not a {kind or 'readable value'} and was left out")
        elif read is not value:
            clean[field] = read
    if source["source_type"] == "task_run" and isinstance(status := clean.get("status"), str):
        clean["status"] = status.lower() if status.lower() in OUTCOMES else outcome(status)
    for field, other in source.get("need", {}).items():
        if clean.get(field) is None and other.startswith("="):
            clean[field] = other[1:]
            notes.append(f"{where}: {field} is not recorded")
        elif clean.get(field) is None and other and clean.get(other) is not None:
            clean[field] = clean[other]
            notes.append(f"{where}: {field} is not recorded, so {other} stands in for it")
        if clean.get(field) is None:
            return None, [*notes, f"{where} rejected: {field} is missing or unreadable"]
    return clean, notes

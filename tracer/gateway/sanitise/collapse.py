import json
import re
from dataclasses import dataclass, field
from typing import Any

TOKENS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+\-]\d{2}:?\d{2})?"), "<TS>"),
    (
        re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
        "<UUID>",
    ),
    (re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-fA-F]{12,}\b"), "<HEX>"),
    (re.compile(r"\"[^\"]*\"|'[^']*'"), "<STR>"),
    (re.compile(r"\b\d+(?:\.\d+)?\b"), "<N>"),
)


def template_of(message: str) -> str:
    for pattern, replacement in TOKENS:
        message = pattern.sub(replacement, message)
    return " ".join(message.split())


SHARED = object()


@dataclass
class TemplateGroup:
    key: tuple[Any, ...]
    template: str
    indices: list[int] = field(default_factory=list)
    times: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)
    extras: dict[str, list[Any]] = field(default_factory=dict)
    samples: list[dict[str, Any]] = field(default_factory=list)

    @property
    def split_value(self) -> Any:
        return None if self.key[-1] is SHARED else self.key[-1]


def plain(value: Any) -> Any:
    return value if isinstance(value, str | int | float | None) else json.dumps(value, sort_keys=True)


def newest(rows: list[tuple[int, str, str | None, dict[str, Any]]], name: str, limit: int) -> set[Any]:
    found: dict[Any, None] = {}
    for _, _, _, fields in reversed(rows):
        found.setdefault(plain(fields.get(name)), None)
        if len(found) > limit:
            break
    return set(list(found)[:limit])


def collapse(
    rows: list[tuple[int, str, str | None, dict[str, Any]]],
    key_fields: tuple[str, ...],
    track_fields: tuple[str, ...],
    sample_fields: tuple[str, ...] = (),
    split: tuple[str, int] | None = None,
) -> list[TemplateGroup]:
    groups: dict[tuple[Any, ...], TemplateGroup] = {}
    apart = newest(rows, *split) if split else set()
    for index, message, time, fields in rows:
        template = template_of(message)
        own = plain(fields.get(split[0])) if split else None
        key = (template, *(plain(fields.get(name)) for name in key_fields), own if own in apart else SHARED)
        group = groups.setdefault(key, TemplateGroup(key=key, template=template))
        group.indices.append(index)
        if time:
            group.times.append(time)
        if len(group.examples) < 2:
            group.examples.append(message)
        for name in track_fields:
            if name in fields:
                group.extras.setdefault(name, []).append(fields[name])
        if sample_fields:
            group.samples.append({"time": time, **{n: fields[n] for n in sample_fields if n in fields}})
    return list(groups.values())

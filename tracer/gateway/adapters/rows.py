import json
from array import array
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SPACE = " \t\n\r"
DECODER = json.JSONDecoder()


class BrokenLayout(Exception):
    pass


def field_of(row: Any, path: str) -> Any:
    current = row
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def skip(text: str, at: int) -> int:
    while at < len(text) and text[at] in SPACE:
        at += 1
    return at


def elements(text: str, at: int) -> Iterator[tuple[int, int, Any]]:
    at = skip(text, at + 1)
    if text[at : at + 1] == "]":
        return
    while True:
        row, end = DECODER.raw_decode(text, at)
        yield at, end, row
        at = skip(text, end)
        mark = text[at : at + 1]
        if mark == "]":
            return
        if mark != ",":
            raise json.JSONDecodeError("Expecting ',' delimiter", text, at)
        at = skip(text, at + 1)


def list_at(text: str, key: str) -> int | None:
    at = skip(text, 0)
    if text[at : at + 1] != "{":
        return None
    at = skip(text, at + 1)
    found: int | None = None
    while text[at : at + 1] == '"':
        name, at = DECODER.raw_decode(text, at)
        at = skip(text, at)
        if text[at : at + 1] != ":":
            return None
        at = skip(text, at + 1)
        if name == key:
            found = at
        _, at = DECODER.raw_decode(text, at)
        at = skip(text, at)
        if text[at : at + 1] == ",":
            at = skip(text, at + 1)
    return found


@dataclass
class RowIndex:
    path: Path
    starts: array[int] = field(default_factory=lambda: array("q"))
    ends: array[int] = field(default_factory=lambda: array("q"))
    values: dict[str, dict[str, array[int]]] = field(default_factory=dict)
    broken: list[int] = field(default_factory=list)
    mixed: set[str] = field(default_factory=set)

    @property
    def count(self) -> int:
        return len(self.starts)

    def rows(self, numbers: Iterable[int]) -> Iterator[tuple[int, Any]]:
        with self.path.open("rb") as handle:
            for number in numbers:
                handle.seek(self.starts[number])
                yield number, parsed(handle.read(self.ends[number] - self.starts[number]))

    def named(self, fields: list[str], names: set[Any]) -> list[int]:
        found: set[int] = set()
        for name in fields:
            held = self.values.get(name, {})
            for value in names:
                if isinstance(value, str):
                    found.update(held.get(value, ()))
        return sorted(found)

    def distinct(self, name: str) -> list[str]:
        return list(self.values.get(name, {}))


def parsed(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def pieces(text: str, key: str | None, by_line: bool) -> Iterator[tuple[int, int, Any]]:
    if by_line:
        at = 0
        for line in text.splitlines(keepends=True):
            if line.strip():
                yield at, at + len(line), parsed(line.encode())
            at += len(line)
        return
    data = json.loads(text)
    whole = isinstance(data, list)
    if key is not None and (not isinstance(data, dict) or key not in data):
        raise BrokenLayout(f"expected top-level key {key!r}")
    if not (isinstance(data[key], list) if key is not None else whole):
        return
    del data
    first = skip(text, 0) if key is None else list_at(text, key)
    if first is None:
        raise BrokenLayout("its list of records could not be located")
    yield from elements(text, first)


def index_rows(
    path: Path,
    text: str,
    key: str | None,
    by_line: bool,
    fields: Iterable[str],
    mixed: Callable[[Iterable[dict[str, Any]]], set[str]],
) -> RowIndex:
    index = RowIndex(path, values={name: {} for name in fields})
    plain = text.isascii()
    at_text = at_bytes = 0
    for start, end, row in pieces(text, key, by_line):
        if plain:
            first, last = start, end
        else:
            first = at_bytes + len(text[at_text:start].encode())
            last = first + len(text[start:end].encode())
            at_text, at_bytes = end, last
        number = index.count
        index.starts.append(first)
        index.ends.append(last)
        if not isinstance(row, dict):
            index.broken.append(number)
            continue
        index.mixed |= mixed([row])
        for name, held in index.values.items():
            if isinstance(value := field_of(row, name), str):
                held.setdefault(value, array("q")).append(number)
    return index

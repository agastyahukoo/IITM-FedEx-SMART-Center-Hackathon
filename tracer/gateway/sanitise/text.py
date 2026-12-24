import re
from collections.abc import Callable
from typing import Any

PLACEHOLDER = re.compile(r"\[(SECRET|EMAIL|PERSON|PHONE|IP|CARD|ID|IBAN)-\d+\]")
WITHHELD = "[WITHHELD: possible secret or personal data found at the final screen]"


def map_strings(value: Any, fn: Callable[[str, str], str], path: str = "") -> Any:
    if isinstance(value, str):
        return fn(path, value)
    if isinstance(value, dict):
        return {key: map_strings(item, fn, f"{path}.{key}" if path else key) for key, item in value.items()}
    if isinstance(value, list):
        return [map_strings(item, fn, path) for item in value]
    return value


def iter_strings(value: Any, path: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, str):
        found.append((path, value))
    elif isinstance(value, dict):
        for key, item in value.items():
            found.extend(iter_strings(item, f"{path}.{key}" if path else key))
    elif isinstance(value, list):
        for item in value:
            found.extend(iter_strings(item, path))
    return found

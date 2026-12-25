"""The last screen before anything is stored or exported: the package and every trace event pass through it."""

import re
import traceback
from functools import lru_cache
from typing import Any

from tracer.gateway.sanitise.credentials import mask_credentials, secret_fields
from tracer.gateway.sanitise.pii import mask_pattern_pii
from tracer.gateway.sanitise.pipeline import TOKEN, looks_secret
from tracer.gateway.sanitise.text import PLACEHOLDER, WITHHELD, iter_strings

IDENTIFIER = re.compile(
    r"[a-z]+(?:_[a-z]+)+|(?:INC|run|bdl|att|rh)[-_][0-9A-Za-z]+|[0-9a-f]{32,64}|/api/v1/runs/run_[0-9A-Z]+/trace"
    r"|[a-z0-9_.\-]+(?:/[a-z0-9_.\-]+)+"
)


@lru_cache(maxsize=8192)
def unsafe(value: str) -> bool:
    if (
        mask_credentials(value, lambda v: "[SECRET-0]")[1]
        or mask_pattern_pii(value, lambda k, v: f"[{k}-0]")[1]
    ):
        return True
    tokens = TOKEN.findall(PLACEHOLDER.sub("", value))
    return any(not IDENTIFIER.fullmatch(t) and looks_secret(t) for t in tokens)


def masked(value: Any) -> bool:
    return isinstance(value, str) and (value == WITHHELD or PLACEHOLDER.fullmatch(value) is not None)


def screen(value: Any, found: list[str], path: str = "") -> Any:
    if isinstance(value, str):
        if unsafe(value):
            found.append(path)
            return WITHHELD
        return value
    if isinstance(value, dict):
        hidden = {k for k in secret_fields(value) if not masked(value[k])}
        checked = {}
        for k, v in value.items():
            inner = f"{path}.{k}" if path else k
            if k in hidden:
                found.append(inner)
            checked[k] = WITHHELD if k in hidden else screen(v, found, inner)
        return checked
    if isinstance(value, list):
        return [screen(v, found, path) for v in value]
    return value


def withheld_in(value: Any) -> bool:
    return any(WITHHELD in text for _, text in iter_strings(value))


def fault(error: BaseException) -> dict[str, str]:
    """What a log may say about an error: its type and place, never its message, which can quote a record."""
    frames = traceback.extract_tb(error.__traceback__)
    last = next((f for f in reversed(frames) if "tracer" in f.filename), frames[-1] if frames else None)
    place = f"{last.filename.rsplit('/', 1)[-1]}:{last.lineno} in {last.name}" if last else "unknown"
    return {"error": type(error).__name__, "at": place}

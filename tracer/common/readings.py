import re
from datetime import UTC, datetime
from typing import Any

from tracer.common.timeutil import iso, parse_ts

FAILED = re.compile(r"(?i)fail|err|abort|cancel|kill|time.?d?.?out|crash|exception|evict|oom|reject")
SUCCEEDED = re.compile(r"(?i)succ|pass|complet|done|finish|^(?:ok|ready|good|green|created|loaded)$")

OUTCOMES = frozenset(
    [
        "success",
        "failed",
        "skipped",
        "running",
        "queued",
        "scheduled",
        "pending",
        "upstream_failed",
        "timed_out",
        "timeout",
        "deferred",
        "restarting",
        "none",
    ]
)


SPACED_OFFSET = re.compile(r"(?<=\d)\s+(?=[+-]\d{2}:?\d{2}$)")


def timestamp(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 1e11 else value
        try:
            return iso(datetime.fromtimestamp(seconds, UTC))
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip().replace(" UTC", "+00:00")
    text = SPACED_OFFSET.sub("", text)
    if re.fullmatch(r"1\d{9}(?:\.\d+)?|1\d{12}", text):
        return timestamp(float(text))
    try:
        return iso(parse_ts(text.replace(",", ".")))
    except ValueError:
        return None


def outcome(raw: Any) -> str:
    said = str(raw or "").strip().lower()
    if said == "upstream_failed":
        return said
    if said == "up_for_retry" or (FAILED.search(said) and not re.search(r"\bno (?:error|failure)", said)):
        return "failed"
    return "success" if SUCCEEDED.search(said) else said

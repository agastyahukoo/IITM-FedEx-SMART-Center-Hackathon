import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from tracer.common.timeutil import parse_ts

DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$", re.I)
UNIT_MS = {"ms": 1.0, "millisecond": 1.0, "s": 1000.0, "sec": 1000.0, "second": 1000.0}
UNIT_MS |= {"m": 60000.0, "min": 60000.0, "minute": 60000.0, "h": 3600000.0, "hour": 3600000.0}
PERCENTILE = re.compile(
    r"\bp(\d{1,2}(?:\.\d+)?)\b|\b(\d{1,2}(?:\.\d+)?)(?:st|nd|rd|th)?[ -]percentile\b", re.I
)
COMPARATOR_WORDS = {
    "at_least": r"at least|no less than|not less than|at or above|>=|≥|gte|ge",
    "at_most": r"at most|no more than|not more than|at or below|<=|≤|lte|le",
    "above": r"above|over|exceeds?|exceeding|more than|greater than|higher than|>|gt",
    "below": r"below|under|less than|fewer than|lower than|drops? below|falls? below|<|lt",
}
COMPARATOR = {name: re.compile(rf"^(?:{words})$", re.I) for name, words in COMPARATOR_WORDS.items()}
QUANTITY = re.compile(
    rf"(?<![\w<>=])(?P<cmp>{'|'.join(COMPARATOR_WORDS.values())})\s*(?:an?\s+(?:minimum|maximum|limit|threshold)\s+of\s+)?"
    r"(?P<value>-?\d+(?:\.\d+)?)\s*"
    r"(?P<unit>%|ms|milliseconds?|secs?|seconds?|s|mins?|minutes?|m|hours?|h|rows?|records?)?(?!\w)",
    re.I,
)
STATUS = re.compile(
    r"\bnon[- ]?2xx\b|\b([1-5])xx\b|\b(?:http|status|code)\s*(\d{3}(?:\s*(?:,|or|/)\s*\d{3})*)\b", re.I
)
WINDOW = re.compile(
    r"\b(?:over|in|during|within|for)\s+the\s+(?:last\s+|past\s+|preceding\s+)?(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|h|m|s)\b",
    re.I,
)
CLOCK_BATCH = re.compile(
    r"\b(\d{1,2}:\d{2})(?:\s*UTC)?\s+(?:batch|run|partition)\b|\b(?:batch|run|partition)\s+(?:of\s+|for\s+|at\s+)?(\d{1,2}:\d{2})\b",
    re.I,
)
ISO_BATCH = re.compile(
    r"\b(?:batch|run|partition)\s+(?:of\s+|for\s+|at\s+)?(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)",
    re.I,
)
BATCH_FIELDS = ("batch", "partition", "logical_date", "execution_date", "data_interval_start")
LATENCY_WORDS = re.compile(r"\b(latency|response time|duration|slow|slower)\b", re.I)
ERROR_WORDS = re.compile(
    r"\b(error|errors|fail|failed|failing|failure|failures|non 2xx|non-2xx|[45]xx|status)\b", re.I
)
QUOTA_WORDS = re.compile(r"\b(quota|usage|limit)\b", re.I)
HEALTH_WORDS = re.compile(r"\b(health|healthy|unhealthy|down|outage|unavailable|incident)\b", re.I)
TABLE_METRICS = {
    "row_count": "row_count",
    "rowcount": "row_count",
    "rows": "row_count",
    "record_count": "row_count",
    "null_rate": "null_rate",
    "null_ratio": "null_rate",
    "null_fraction": "null_rate",
    "null_share": "null_rate",
}
TABLE_WORDS = re.compile(r"\b(row count|rowcount|record count|null (?:rate|ratio|fraction|share))\b", re.I)
SERVICE_METRICS = {"latency", "error_share", "quota", "health"}
COMPARISON = {"above": "above", "at_least": "at or above", "below": "below", "at_most": "at or below"}


@dataclass(frozen=True)
class AlertRule:
    metric: str
    comparator: str = "at_least"
    threshold: float | None = None
    percentile: float | None = None
    statuses: str = "default"
    window: timedelta | None = None
    batch: datetime | None = None
    basis: dict[str, str] = field(default_factory=dict)
    unit: str | None = None
    column: str | None = None
    unsupported: str | None = None
    conflicts: tuple[str, ...] = ()
    evidence_id: str | None = None

    def explicit_table_rule(self) -> bool:
        return (
            self.metric not in SERVICE_METRICS
            and self.metric != "unknown"
            and (self.threshold is not None or self.unsupported is not None or "comparator" in self.basis)
        )

    def breached(self, observed: float) -> bool:
        assert self.threshold is not None
        return {
            "above": observed > self.threshold,
            "at_least": observed >= self.threshold,
            "below": observed < self.threshold,
            "at_most": observed <= self.threshold,
        }[self.comparator]

    def comparison(self) -> str:
        return COMPARISON.get(self.comparator, self.comparator)

    def describe(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "comparator": self.comparator,
            "threshold": self.threshold,
            "unit": self.unit,
            "column": self.column,
            "percentile": self.percentile,
            "statuses": self.statuses,
            "window_minutes": self.window.total_seconds() / 60 if self.window else None,
            "unsupported_comparator": self.unsupported,
            "conflicts": list(self.conflicts),
            "basis": self.basis,
        }


def text_of(values: dict[str, Any]) -> str:
    parts = [values.get("threshold"), values.get("message"), values.get("rule")]
    return " ".join(str(p) for p in parts if isinstance(p, str)).replace("_", " ")


def duration(value: Any) -> timedelta | None:
    if isinstance(value, int | float) and value > 0:
        return timedelta(minutes=float(value))
    match = DURATION.match(str(value or "").strip())
    if not match or not any(match.groups()):
        return None
    days, hours, minutes, seconds = (float(g or 0) for g in match.groups())
    span = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
    return span if span > timedelta(0) else None


def unit_ms(unit: str) -> float | None:
    unit = unit.lower()
    return UNIT_MS.get(unit) or UNIT_MS.get(unit.rstrip("s"))


def comparator_named(value: str) -> str | None:
    cleaned = " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())
    return next((name for name, pattern in COMPARATOR.items() if pattern.match(cleaned)), None)


def metric_of(values: dict[str, Any], text: str) -> str:
    named = str(values.get("metric") or "").lower().replace("-", "_").replace(" ", "_")
    if named in SERVICE_METRICS:
        return named
    if named in {"error_rate", "errors", "error_ratio"}:
        return "error_share"
    if named in TABLE_METRICS:
        return TABLE_METRICS[named]
    if re.fullmatch(r"[a-z][a-z0-9_.]{1,63}", named) and named not in {"unknown", "none", "metric"}:
        return named
    if found := TABLE_WORDS.search(text):
        return TABLE_METRICS[found.group(1).lower().replace(" ", "_")]
    if PERCENTILE.search(text) or LATENCY_WORDS.search(text):
        return "latency"
    stated = STATUS.search(text) or (ERROR_WORDS.search(text) and "%" in text)
    if stated:
        return "error_share"
    if QUOTA_WORDS.search(text):
        return "quota"
    if HEALTH_WORDS.search(text):
        return "health"
    return "error_share" if ERROR_WORDS.search(text) else "unknown"


def statuses_of(values: dict[str, Any], text: str) -> str | None:
    named = str(values.get("status_class") or "").lower()
    if named:
        return "non_2xx" if named.replace("-", "_") in {"non_2xx", "non2xx"} else named
    match = STATUS.search(text)
    if not match:
        return None
    if match.group(1):
        return f"{match.group(1)}xx"
    if match.group(2):
        return ",".join(re.findall(r"\d{3}", match.group(2)))
    return "non_2xx"


def batch_of_alert(values: dict[str, Any], fired_at: datetime) -> datetime | None:
    for name in BATCH_FIELDS:
        value = values.get(name)
        if isinstance(value, str) and value.strip():
            try:
                return parse_ts(value)
            except ValueError:
                text = value
                break
    else:
        text = str(values.get("message") or "")
    iso_match = ISO_BATCH.search(text)
    if iso_match:
        try:
            return parse_ts(iso_match.group(1))
        except ValueError:
            pass
    clock = CLOCK_BATCH.search(text) or re.fullmatch(r"\s*(\d{1,2}:\d{2})\s*", text)
    if not clock:
        return None
    hour, minute = (int(p) for p in next(g for g in clock.groups() if g).split(":"))
    if hour > 23 or minute > 59:
        return None
    resolved = fired_at.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return resolved - timedelta(days=1) if resolved > fired_at else resolved


def scaled(metric: str, value: float, unit: str) -> float | None:
    if metric == "error_share":
        return value / 100 if unit == "%" else None
    if metric == "latency":
        scale = unit_ms(unit) if unit and unit != "%" else None
        return value * scale if scale else None
    if metric == "null_rate":
        return value / 100 if unit == "%" else value if not unit else None
    if metric == "row_count":
        return value if not unit or unit.startswith(("row", "record")) else None
    return None


def stated_quantities(text: str, metric: str) -> list[tuple[str, float]]:
    found = []
    for match in QUANTITY.finditer(text):
        comparator = comparator_named(match.group("cmp"))
        value = scaled(metric, float(match.group("value")), (match.group("unit") or "").lower())
        if comparator and value is not None:
            found.append((comparator, value))
    return found


def number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+(?:\.\d+)?\s*", value):
        return float(value)
    return None


def read_rule(values: dict[str, Any], fired_at: datetime) -> AlertRule:
    text = text_of(values)
    metric = metric_of(values, text)
    basis: dict[str, str] = {}
    comparator, threshold, percentile, unsupported = "at_least", None, None, None
    conflicts: list[str] = []
    stated = stated_quantities(text, metric)
    named = number(values.get("threshold"))
    if named is not None:
        threshold, basis["threshold"] = named, "alert"
        threshold = threshold / 100 if metric == "error_share" and threshold > 1 else threshold
        comparator = "above"
    elif stated:
        (comparator, threshold), basis["threshold"] = stated[0], "alert"
    raw = values.get("comparator")
    if isinstance(raw, str) and raw.strip():
        resolved = comparator_named(raw)
        if resolved is None:
            unsupported = raw.strip()[:40]
        else:
            comparator = resolved
        basis["comparator"] = "alert"
    elif named is not None and stated:
        comparator = stated[0][0]
    if named is not None or (isinstance(raw, str) and raw.strip()):
        conflicts = [
            f"the message states {COMPARISON[c]} {v:g}; the structured rule {COMPARISON.get(comparator, comparator)}"
            f" {threshold:g} was used"
            for c, v in stated
            if threshold is not None and (c != comparator or v != threshold)
        ][:2]
    if metric == "latency":
        found = PERCENTILE.search(text)
        named_pct = number(values.get("percentile"))
        if named_pct is not None:
            percentile, basis["percentile"] = named_pct, "alert"
        elif found:
            percentile, basis["percentile"] = float(found.group(1) or found.group(2)), "alert"
    statuses = statuses_of(values, text)
    if statuses:
        basis["statuses"] = "alert"
    window = duration(values.get("window"))
    if window is None and (spoken := WINDOW.search(text)):
        scale = unit_ms(spoken.group(2))
        window = timedelta(milliseconds=float(spoken.group(1)) * scale) if scale else None
    if window is not None:
        basis["window"] = "alert"
    batch = batch_of_alert(values, fired_at)
    if batch is not None:
        basis["batch"] = "alert"
    unit = values.get("unit") if isinstance(values.get("unit"), str) else None
    column = values.get("column") if isinstance(values.get("column"), str) else None
    return AlertRule(
        metric,
        comparator,
        threshold,
        percentile,
        statuses or "default",
        window,
        batch,
        basis,
        unit,
        column,
        unsupported,
        tuple(conflicts),
    )

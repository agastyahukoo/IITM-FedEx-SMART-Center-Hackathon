import re
from collections import Counter
from typing import Any

from tracer.common.readings import timestamp
from tracer.ingest.formats import Collected
from tracer.ingest.reshape import Row, flattened, plain

TITLE = ("summary", "title", "short_description", "subject", "headline")
DETAIL = ("description", "body", "text", "details", "content", "long_description")
OPENED = ("created", "created_at", "opened_at", "opened", "reported_at", "sys_created_on", "submitted_at")
RANK = ("priority", "severity", "urgency", "impact")
PLACE = ("components", "component", "cmdb_ci", "affected", "affected_service", "service", "labels")
NOT_A_REPORT = {"merged_at", "merge_commit_sha", "resolved_at", "closed_at", "rule", "sha"}
MOST_NAMES_SHARE = 0.5
ENOUGH = 0.6


def known_names(into: Collected) -> dict[str, str]:
    names: dict[str, str] = {}
    for row in into.native.get("pipeline_runs.json", []):
        names |= {str(row[k]): k for k in ("pipeline", "task") if isinstance(row, dict) and row.get(k)}
    for row in into.native.get("lineage.json", []):
        if isinstance(row, dict):
            names |= {str(row[k]): "table" for k in ("from", "to") if row.get(k) and str(row[k]) not in names}
    for row in into.native.get("api_attempts.jsonl", []):
        if isinstance(row, dict) and row.get("service"):
            names[str(row["service"])] = "service"
    for row in into.native.get("catalog.json", []):
        if isinstance(row, dict) and row.get("name"):
            names[str(row["name"])] = str(row.get("type") or "unknown")
    return names | into.assets


def failed_names(into: Collected) -> set[str]:
    native = [r for r in into.native.get("pipeline_runs.json", []) if isinstance(r, dict)]
    return {str(r.get("task")) for r in [*into.runs, *native] if r.get("status") == "failed"}


def subject(text: str, names: dict[str, str], failed: set[str]) -> str | None:
    exact = [n for n in names if re.search(rf"(?<![\w.\-]){re.escape(n)}(?![\w\-])", text, re.I)]
    if not exact:
        said = f"_{plain(text)}_"
        exact = [n for n in names if len(plain(n)) > 3 and f"_{plain(n)}_" in said]
    if exact:
        return max(exact, key=lambda n: (n in failed, len(n), n))
    parts = {n: set(plain(n).split("_")) for n in names}
    common = Counter(w for words in parts.values() for w in words)
    said_words = {w for word in plain(text).split("_") for w in (word, word.removesuffix("s"))}
    scores: dict[str, float] = {}
    for name, words in parts.items():
        own = {w for w in words if common[w] <= max(1, MOST_NAMES_SHARE * len(names)) and len(w) > 2}
        hit = own & (said_words | {f"{w}s" for w in said_words})
        if len(hit) >= 2 or (hit and len(own) == 1):
            scores[name] = len(hit) / len(own)
    best = max(scores.values(), default=0.0)
    top = [n for n, score in scores.items() if score == best]
    return top[0] if best >= ENOUGH and len(top) == 1 else None


def words_of(value: Any) -> str:
    if isinstance(value, dict):
        value = next((value[k] for k in ("name", "display_value", "value", "label") if k in value), "")
    if isinstance(value, list):
        return ", ".join(filter(None, (words_of(v) for v in value)))
    return str(value) if isinstance(value, str | int) else ""


def found(rows: list[Row], names: tuple[str, ...]) -> str:
    for name in names:
        for row in rows:
            for key, value in row.items():
                if plain(key) == name and (text := words_of(value).strip()):
                    return text
    return ""


def ticket(data: Any, into: Collected) -> bool:
    if isinstance(data, dict) and isinstance(data.get("issues"), list):
        data = data["issues"]
    if isinstance(data, list):
        data = data[0] if len(data) == 1 else None
    if not isinstance(data, dict):
        return False
    flat = flattened(data)
    if any(flat.get(k) for k in NOT_A_REPORT):
        return False
    layers = [flat, data, *(v for v in data.values() if isinstance(v, dict))]
    title, detail = found(layers, TITLE), found(layers, DETAIL)
    opened = timestamp(found(layers, OPENED))
    if not title or not (detail or opened):
        return False
    place = found(layers, PLACE)
    said = [title.rstrip(".") + ".", detail, f"Component: {place}." if place else ""]
    into.readme = "\n".join(filter(None, [into.readme, " ".join(filter(None, said))])).strip()
    if opened:
        into.told_at.append(opened)
    into.told_severity = into.told_severity or found(layers, RANK)
    return True

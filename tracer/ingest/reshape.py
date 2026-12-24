import re
from collections.abc import Callable
from typing import Any

from tracer.common.readings import OUTCOMES, outcome, timestamp

Row = dict[str, Any]
Value = Callable[[Row, str], Any]

PAIRS = (
    ("from", "to"),
    ("was", "is"),
    ("before", "after"),
    ("old", "new"),
    ("previous", "current"),
    ("prior", "now"),
)
SETTING = ("setting", "field", "property", "attribute", "parameter", "option", "variable", "key", "path")
WORK = ("name", "app", "application", "workload", "process", "function", "script")
CHANGED = re.compile(r"chang|config|env|setting|diff|param|field|attribute|update|modif")
WHO = {"user", "username", "author", "sender", "from", "posted_by"}
SAID = ("text", "message", "body", "content")


def plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()).strip("_")


def named(row: Row) -> dict[str, str]:
    return {plain(k): k for k in reversed(list(row))}


def as_setting(row: Row, nested: bool = False) -> Row | None:
    keys = named(row)
    pair = next(((keys[a], keys[b]) for a, b in PAIRS if a in keys and b in keys), None)
    if pair is None or any(isinstance(row[k], dict | list) for k in pair):
        return None
    names = (*SETTING, "name") if nested else SETTING
    setting = next((keys[n] for n in names if n in keys and isinstance(row[keys[n]], str)), None)
    if setting is None:
        return None
    rest = {k: v for k, v in row.items() if k not in (*pair, setting)}
    return {**rest, "setting": row[setting], "previous_value": row[pair[0]], "new_value": row[pair[1]]}


def spread(row: Row) -> list[Row]:
    parent = {k: v for k, v in row.items() if not isinstance(v, dict | list)}
    found: list[Row] = []
    for key, item in row.items():
        if not CHANGED.search(plain(key)):
            continue
        items = item if isinstance(item, list) else [item]
        if isinstance(item, dict) and all(isinstance(v, dict) for v in item.values()):
            items = [{"name": k, **v} for k, v in item.items()]
        for child in items:
            if isinstance(child, dict) and (changed := as_setting(child, nested=True)):
                found.append({**parent, **changed})
    return found


def rows_as_told(rows: list[Row], value: Value) -> list[Row]:
    found: list[Row] = []
    for row in rows:
        timed = any(value(row, m) is not None for m in ("changed", "when", "start"))
        if timed and (several := spread(row)):
            found += several
        elif timed and (changed := as_setting(row)):
            found.append(changed)
        elif (work := unnamed_work(row, value)) is not None:
            found.append({**row, "task": work})
        else:
            found.append(row)
    return found


def unnamed_work(row: Row, value: Value) -> str | None:
    if value(row, "task") or value(row, "pipeline") or value(row, "start") is None:
        return None
    if outcome(value(row, "status")) not in OUTCOMES - {"none"}:
        return None
    keys = named(row)
    return next((str(row[keys[n]]) for n in WORK if n in keys and isinstance(row[keys[n]], str)), None)


def flattened(data: Row) -> Row:
    found: Row = {}
    inner: list[Row] = []
    for key, item in data.items():
        if isinstance(item, dict):
            label = next(
                (item[k] for k in ("name", "summary", "display_name") if isinstance(item.get(k), str)), None
            )
            if label:
                found[key] = label
            inner.append(item)
        elif not isinstance(item, list):
            found[key] = item
    for item in inner:
        found = {**flattened(item), **found}
    return found


def status_page(data: Any) -> list[Row]:
    page = data.get("page") if isinstance(data, dict) else None
    incidents = data.get("incidents") if isinstance(data, dict) else None
    if not isinstance(page, dict) or not page.get("name") or not isinstance(incidents, list):
        return []
    return [
        {
            "id": i.get("id"),
            "service": page["name"],
            "started_at": i.get("started_at") or i.get("created_at"),
            "ended_at": i.get("resolved_at"),
            "summary": i.get("name"),
        }
        for i in incidents
        if isinstance(i, dict)
    ]


def label_of(labels: Row, own: tuple[str, ...]) -> str | None:
    keys = named(labels)
    return next((str(labels[keys[n]]) for n in own if n in keys), None)


SUBJECT = (
    "table",
    "table_id",
    "dataset",
    "topic",
    "subscription_id",
    "job",
    "job_name",
    "task",
    "service",
    "instance",
)


def series(data: Any) -> list[Row]:
    found: list[Row] = []
    inner = data.get("data") if isinstance(data, dict) else None
    for item in inner.get("result") or [] if isinstance(inner, dict) and "resultType" in inner else []:
        labels = item.get("metric") or {}
        subject = label_of(labels, SUBJECT)
        for point in item.get("values") or [item.get("value")]:
            if not isinstance(point, list) or len(point) != 2:
                continue
            at, reading = point
            found.append(
                {
                    "asset": subject,
                    "metric": labels.get("__name__"),
                    "column": labels.get("column"),
                    "sampled_at": at,
                }
                | {"value": reading}
            )
    listed = data.get("timeSeries") if isinstance(data, dict) else None
    for item in listed if isinstance(listed, list) else []:
        labels = {
            **(item.get("resource") or {}).get("labels", {}),
            **(item.get("metric") or {}).get("labels", {}),
        }
        name = str((item.get("metric") or {}).get("type") or "").rsplit("/", 1)[-1]
        for point in item.get("points") or []:
            reading = next(iter((point.get("value") or {}).values()), None)
            at = (point.get("interval") or {}).get("endTime")
            found.append(
                {"asset": label_of(labels, SUBJECT), "metric": name, "sampled_at": at, "value": reading}
            )
    return [r for r in found if r["asset"] and r["metric"]]


def conversation(rows: list[Row]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for row in rows:
        keys = named(row)
        said = next((row[keys[k]] for k in SAID if k in keys and isinstance(row[keys[k]], str)), None)
        at = next(
            (
                s
                for k in ("ts", "timestamp", "time", "date", "at")
                if k in keys and (s := timestamp(row[keys[k]]))
            ),
            None,
        )
        if (
            said is None
            or at is None
            or not keys.keys() & WHO
            or keys.keys() & {"severity", "level", "status", "job"}
        ):
            return []
        found.append((at, said))
    return found


def patches(row: Row) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for item in next(
        (v for k, v in row.items() if plain(k) in {"files", "changes", "diffs"} and isinstance(v, list)), []
    ):
        if not isinstance(item, dict):
            continue
        path = next((item[k] for k in ("filename", "new_path", "path") if isinstance(item.get(k), str)), None)
        body = next((item[k] for k in ("patch", "diff") if isinstance(item.get(k), str)), None)
        if path and body:
            found.append((path, f"--- a/{path}\n+++ b/{path}\n{body}\n"))
    return found


KINDS = (
    r"runs?|executions?|history|histories|versions?|snapshots?|logs?|metrics?|stats|statistics|samples|series|schemas?|"
    r"columns|tables?|jobs?|tasks?|records?|rows|items|entries|data|list|results?|details|instances?|status|state|all|"
    r"input|output|evidence|incident|context|recent|last|days?|dag|dags|pipelines?|services?|measurements?|values?"
)
KIND = re.compile(rf"(?i)(?:^|[_\-. ])(?:{KINDS})(?=$|[_\-. ])")


def subject_from(label: str) -> str | None:
    for part in reversed(label.split("/")):
        rest = part
        while (shorter := KIND.sub("", rest).strip("_-. ")) != rest:
            rest = shorter
        if rest and not rest.isdigit():
            return rest
    return None


LINKS = re.compile(r"edge|lineage|link|depend|flow|graph|upstream|downstream|children|parents")


def linked(key: str, item: Any) -> list[Row]:
    if not LINKS.search(key):
        return []
    if (
        isinstance(item, list)
        and item
        and all(isinstance(p, list) and len(p) == 2 and all(isinstance(n, str) for n in p) for p in item)
    ):
        return [{"from": a, "to": b} for a, b in item]
    if (
        isinstance(item, dict)
        and item
        and all(isinstance(v, list) and all(isinstance(n, str) for n in v) for v in item.values())
    ):
        if re.search(r"depend|upstream|parents", key):
            return [{"from": n, "to": name} for name, names in item.items() for n in names]
        if re.search(r"downstream|children", key):
            return [{"from": name, "to": n} for name, names in item.items() for n in names]
    return []

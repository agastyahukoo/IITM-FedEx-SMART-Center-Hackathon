import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

Package = dict[str, Any]
Record = dict[str, Any]
Key = tuple[str, str]

SHOWN = 12
VALUE = 60
CONCLUSIONS = (
    ("verdict", ("observation", "verdict")),
    ("severity", ("observation", "severity", "level")),
    ("failure_class", ("diagnosis", "failure_class")),
    ("leading_mechanism", ("diagnosis", "leading_mechanism")),
    ("cause_grade", ("diagnosis", "cause_grade")),
    ("root_cause_statement", ("diagnosis", "root_cause_statement")),
    ("status", ("recommendation", "status")),
    ("description", ("recommendation", "description")),
    ("advice_grade", ("recommendation", "advice_grade")),
    ("withheld_reason", ("recommendation", "withheld_reason")),
)

LABELS = (
    "version",
    "revision",
    "deploy_id",
    "run_id",
    "job_id",
    "manifest_id",
    "request_id",
    "alert_id",
    "rule",
)
WORDY = ("message", "summary", "migration_note", "description", "excerpt", "error", "note", "body", "comment")

PROPERTY_WORDS = {"null": "nullable", "nulls": "nullable", "nullability": "nullable", "units": "unit"}
COMMON = frozenset(
    [
        "what",
        "which",
        "when",
        "where",
        "who",
        "whom",
        "whose",
        "why",
        "how",
        "the",
        "and",
        "are",
        "was",
        "were",
        "for",
        "from",
        "with",
        "that",
        "this",
        "these",
        "those",
        "does",
        "did",
        "has",
        "have",
        "had",
        "can",
        "could",
        "should",
        "would",
        "will",
        "shall",
        "may",
        "might",
        "must",
        "not",
        "its",
        "it",
        "is",
        "be",
        "been",
        "being",
        "there",
        "their",
        "they",
        "you",
        "your",
        "our",
        "please",
        "show",
        "tell",
        "give",
        "check",
        "confirm",
        "explain",
        "about",
        "into",
        "onto",
        "over",
        "under",
        "after",
        "before",
        "between",
        "new",
        "old",
        "field",
        "fields",
        "column",
        "columns",
        "table",
        "value",
        "values",
        "record",
        "records",
        "policy",
        "same",
        "any",
        "all",
        "more",
        "evidence",
    ]
)
PREFERRED = ("data_contract", "schema_snapshot", "deployment", "batch_manifest", "warehouse_job", "task_run")


def follow_up_basis(reviewed: Package, current: Package) -> str:
    """Whether the new revision looked again at the same frozen evidence or received new evidence."""
    old, new = (p["identity"] for p in (reviewed, current))
    before = {r["sha256"] for r in reviewed["evidence"]["records"]}
    added = [r for r in current["evidence"]["records"] if r["sha256"] not in before]
    more = (
        f"{len(added)} further record{'' if len(added) == 1 else 's'} of it" if added else "no further record"
    )
    sources = [(i.get("input_source") or {}).get("digest") for i in (old, new)]
    parent = f"revision {old['revision']}"
    if sources[0] != sources[1]:
        when = (new.get("input_source") or {}).get("collected_at") or "after that review"
        return f"New evidence was received since {parent} (collected {when}); {len(added)} records differ."
    return (
        f"The same evidence as in {parent} was read again, up to the same cutoff ({new['data_cutoff']});"
        f" {more} was read. Nothing newer was collected."
    )


def shown(value: Any) -> str:
    return "none" if value in (None, "") else str(value).lower() if isinstance(value, bool) else str(value)


def conclusion(package: Package, path: tuple[str, ...]) -> Any:
    value: Any = package
    for step in path:
        value = value.get(step) if isinstance(value, dict) else None
    return value


def resource_of(package: Package, record: Record) -> str:
    names = package["investigation"]["handles"]
    values = record["values"]
    own = values.get("asset") or values.get("table") or values.get("task") or values.get("service")
    return str(own or names.get(record.get("resource_handle") or "") or record["source_type"])


def title(package: Package, record: Record) -> str:
    kind = record["source_type"].replace("_", " ")
    label = next((str(v) for key in LABELS if (v := record["values"].get(key)) not in (None, "")), "")
    at = record.get("event_time")
    named = f"{resource_of(package, record)}: {kind}{f' {label}' if label else ''}{f' of {at}' if at else ''}"
    return f"{named} ({record['evidence_id']})"


def grouped(package: Package) -> dict[Key, dict[str, Record]]:
    found: dict[Key, dict[str, Record]] = defaultdict(dict)
    for record in package["evidence"]["records"]:
        kind, origin = record["source_type"], record["origin_key"]

        found[kind, origin.rpartition(":")[0] if kind == "repo_file" else origin][record["sha256"]] = record
    return found


def text_of(records: dict[str, Record]) -> dict[str, str]:
    return {n: line for r in records.values() for n, line in (r["values"].get("lines") or {}).items()}


def edited(old: dict[str, Record], new: dict[str, Record]) -> str:
    before, after = text_of(old), text_of(new)
    numbers = sorted((n for n in before if n in after and before[n] != after[n]), key=int)
    return f"line {', '.join(numbers[:6])} differ{'s' if len(numbers) == 1 else ''}" if numbers else ""


def leaves(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from leaves(inner, f"{key} of {path}" if path else str(key))
    elif isinstance(value, list):
        for number, inner in enumerate(value, 1):
            name = inner.get("name") if isinstance(inner, dict) else None
            yield from leaves(inner, str(name or f"{path} {number}"))
    else:
        yield path, shown(value)


def differences(old: Record, new: Record) -> str:
    before, after = dict(leaves(old["values"])), dict(leaves(new["values"]))
    parts = []
    for path in [*before, *(p for p in after if p not in before)]:
        was, now = before.get(path), after.get(path)
        if was == now:
            continue
        wordy = path.split(" of ")[0] in WORDY or max(len(was or ""), len(now or "")) > VALUE
        parts.append(f"{path} was reworded" if wordy else f"{path} {was or 'absent'} → {now or 'absent'}")
    return "; ".join(parts[:4]) + (f" and {len(parts) - 4} more" if len(parts) > 4 else "")


def listed(lines: list[str]) -> list[str]:
    return [*lines[:SHOWN], f"and {len(lines) - SHOWN} more"] if len(lines) > SHOWN else lines


def reread(package: Package, record: Record, reads: set[tuple[str, str]]) -> bool:
    names = package["investigation"]["handles"]
    return (record["capability"], names.get(record.get("resource_handle") or "", "")) in reads


def evidence_changes(before: Package, after: Package, reads: set[tuple[str, str]]) -> dict[str, list[str]]:
    old, new = grouped(before), grouped(after)
    added: list[str] = []
    changed: list[str] = []
    removed: list[str] = []
    unread: list[str] = []
    for key, records in new.items():
        if key[0] == "repo_file" and key in old:
            if said := edited(old[key], records):
                changed.append(f"{title(after, next(iter(records.values())))}: {said}")
            continue
        for digest, record in records.items():
            if key not in old:
                added.append(title(after, record))
            elif digest not in old[key]:
                earlier = next((r for d, r in old[key].items() if d not in records), None)
                if earlier is None:
                    added.append(title(after, record))
                elif said := differences(earlier, record):
                    changed.append(f"{title(after, record)}: {said}")
    for key, records in old.items():
        if key not in new:
            for record in records.values():
                (removed if reread(before, record, reads) else unread).append(title(before, record))
    found = {
        "evidence_added": added,
        "evidence_changed": changed,
        "evidence_removed": removed,
        "evidence_not_read_again": unread,
    }
    return {name: listed(lines) for name, lines in found.items() if lines}


def outstanding(package: Package) -> list[str]:
    diagnosis = package["diagnosis"]
    return [
        *diagnosis["missing_checks"],
        *diagnosis["open_questions"],
        *package["recommendation"]["prerequisites"],
    ]


def what_changed(before: Package, after: Package, reads: set[tuple[str, str]]) -> dict[str, list[str]]:
    changed: dict[str, list[str]] = {}
    for name, path in CONCLUSIONS:
        was, now = conclusion(before, path), conclusion(after, path)
        if was != now:
            changed[name] = [shown(was), shown(now)]
    changed |= evidence_changes(before, after, reads)
    for name, was_open, now_open in (
        ("gaps", before["investigation"]["coverage_gaps"], after["investigation"]["coverage_gaps"]),
        ("questions", outstanding(before), outstanding(after)),
    ):
        if closed := [x for x in was_open if x not in now_open]:
            changed[f"{name}_closed"] = listed(closed)
        if opened := [x for x in now_open if x not in was_open]:
            changed[f"{name}_opened"] = listed(opened)
    return changed


def items_of(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for inner in value.values():
            yield from items_of(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from items_of(inner)


def said_by(item: dict[str, Any], properties: set[str]) -> str:
    plain = {
        k: v
        for k, v in item.items()
        if not isinstance(v, dict | list) and k not in WORDY and v not in (None, "") and len(str(v)) <= VALUE
    }
    wanted = {k: v for k, v in plain.items() if k in properties or k in ("name", "replaces")}
    chosen = wanted if set(wanted) - {"name", "replaces"} else plain
    name = chosen.pop("name", None)
    facts = ", ".join(f"{k.replace('_', ' ')} {shown(v)}" for k, v in list(chosen.items())[:6])
    return f"{name} has {facts}" if name and facts else str(name or facts)


def on_the_question(question: str, package: Package, fresh: set[str]) -> list[str]:
    words = {w.strip(".-").lower() for w in re.findall(r"[A-Za-z0-9_][\w.\-]*", question)}
    words = {w for w in words if len(w) > 2 and w not in COMMON}
    properties = words | {PROPERTY_WORDS[w] for w in words if w in PROPERTY_WORDS}
    found: list[tuple[tuple[Any, ...], str]] = []
    direct = False
    for record in package["evidence"]["records"]:
        if record["flags"]:
            continue
        resource = resource_of(package, record)
        for item in items_of(record["values"]):
            named = {str(v).lower() for k, v in item.items() if isinstance(v, str) and k not in WORDY} & words
            about = resource.lower() in words
            asked = properties & {str(k).lower() for k in item}
            if not named and not (about and asked):
                continue
            if not (text := said_by(item, properties)):
                continue
            kind = record["source_type"]
            direct = direct or bool(named and asked)
            order = (
                not (named and asked),
                record["evidence_id"] not in fresh,
                PREFERRED.index(kind) if kind in PREFERRED else len(PREFERRED),
                int(record["evidence_id"][1:]),
            )
            found.append((order, f"{title(package, record)} records: {text}."))
    lines: list[str] = []
    for order, line in sorted(found, key=lambda pair: pair[0]):
        if line not in lines and not (direct and order[0]):
            lines.append(line)
    return lines[:3]


def follow_up_answer(question: str, before: Package, after: Package, changed: dict[str, list[str]]) -> str:
    known = grouped(before)
    fresh = {
        record["evidence_id"]
        for key, records in grouped(after).items()
        for digest, record in records.items()
        if digest not in known.get(key, {})
    }
    lines = on_the_question(question, after, fresh)
    parts = lines or ["No structured record of this revision describes what the question names."]
    counts = [
        f"{len(changed[key])} {word}"
        for key, word in (
            ("evidence_added", "new"),
            ("evidence_changed", "changed"),
            ("evidence_removed", "no longer there"),
        )
        if key in changed
    ]
    revision = before["identity"]["revision"]
    parts.append(
        f"Compared with revision {revision}, records: {', '.join(counts)}."
        if counts
        else f"The sources returned the same records as for revision {revision}."
    )
    advice = after["recommendation"]
    if advice["status"] == "withheld_pending_evidence":
        parts.append(
            f"The action stays withheld: {advice['withheld_reason'] or 'the evidence is not sufficient'}."
        )
    elif advice["status"] == "proposed_not_applied":
        again = before["recommendation"]["status"] == advice["status"]
        parts.append(f"A change is {'still' if again else 'now'} proposed for review; nothing was applied.")
    else:
        parts.append("No change is proposed.")
    return " ".join(parts)

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from tracer.domain.reasoning import Claim, ClaimStatus
from tracer.worker.book import EvidenceBook
from tracer.worker.grounding import stem

NOT_VERIFIED = "Inferred, not fully verified: "
POSSIBLE_TRIGGER = "Possible trigger, not fully verified: "
FLAGGED = re.compile(r"\[FLAGGED-TEXT-\d+\]")
SYSTEM_ID = re.compile(r"\b[CEDH]\d+\b")
CITING = re.compile(r"(?i)\s*[,(\[]?\s*(?:\b(?:citing|see|per|from|as in|and)\s+)?\b[CEDH]\d+\b\s*[)\]]?")
QUOTED = re.compile(r"“([^”]*)”|\"([^\"]*)\"")
WORD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/\-@%+$]*|[→<>=]")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
CONTRACTED = re.compile(
    r"(?i)\b(can|do|does|did|is|are|was|were|has|have|had|could|would|should|wo)n[’']?t\b"
)
STAMP = re.compile(r"\d{4}-\d\d-\d\d(?:t\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:z|[+\-]\d\d:?\d\d)?)?")
NUMBER = re.compile(r"[+\-]?\d[\d,]*(?:\.\d+)?%?")
FREE = frozenset(["a", "an", "the", "this", "that", "these", "those", "its", "has", "have", "had"])
DENIAL = frozenset(["not", "no", "never", "none", "neither", "nor", "without", "cannot", "nothing"])
SAME = {"is": "be", "was": "be", "are": "be", "were": "be"}
KINDS = {
    "task": {"task", "job", "step", "stage", "run"},
    "pipeline": {"pipeline", "dag", "flow", "workflow"},
    "table": {"table", "dataset", "view"},
    "service": {"service", "api"},
    "dashboard": {"dashboard", "report"},
}
KIND_WORDS = frozenset().union(*KINDS.values())
REPORTED = re.compile(r"(?i)^(?:reported|said|says|reports|returned|raised|gave)(?: (?:the )?error)?$")

DENIED = "it changes whether the claim is affirmed or denied"
MOVED = "it puts the parts of the claim in another order"
AMOUNT = "it states a number, time or version that the claim does not"
ADDED = "it adds something that the claim does not say"
LEFT_OUT = "it leaves out a part of the claim"
CAVEAT = "it leaves out how sure the claim is or what it does not cover"
OTHER = "it names a component that the claim does not, or one that could be several"


def words(text: str) -> list[str]:
    plain = CONTRACTED.sub(lambda m: f"{'ca' if m[1].lower() == 'can' else m[1]} not", text)
    found = [w.rstrip(".:,;/-").lower() for w in WORD.findall(plain)]
    return [w for w in found if w]


def sentences(text: str) -> list[str]:
    held: list[str] = []

    def hold(match: re.Match[str]) -> str:
        held.append(match[0])
        return f"\x00{len(held) - 1}\x00"

    masked = QUOTED.sub(hold, text)
    parts = [p for p in SENTENCE_END.split(masked) if p.strip()]
    return [re.sub(r"\x00(\d+)\x00", lambda m: held[int(m[1])], p).strip() for p in parts]


def same(left: str, right: str) -> bool:
    if left == right or SAME.get(left, left) == SAME.get(right, right):
        return True
    plain = left.isalpha() and right.isalpha()
    if NUMBER.fullmatch(left) and NUMBER.fullmatch(right):
        return left.replace(",", "") == right.replace(",", "")
    return plain and stem(left) == stem(right)


def name_parts(name: str) -> list[str]:
    return [p for p in re.split(r"[^a-z0-9]+", name.lower()) if p]


def within(parts: list[str], name: list[str]) -> bool:
    rest = iter(name)
    return all(p in rest for p in parts)


def refers(said: list[str], name: str, names: Mapping[str, str], near: set[str]) -> bool:
    own = name_parts(name)

    parts = [w for w in said if w not in FREE and (w not in KIND_WORDS or w in own)]
    kinds = [w for w in said if w in KIND_WORDS and w not in parts]
    if not parts and not kinds:
        return False

    def fits(other: str) -> bool:
        allowed = KINDS.get(names.get(other, ""), set())
        return within(parts, name_parts(other)) and all(w in allowed for w in kinds)

    candidates = near if not parts else {*names, *near}
    return fits(name) and [n for n in candidates if fits(n)] == [name]


def aligned(
    said: list[str], unit: list[str], names: Mapping[str, str], near: set[str], i: int = 0, j: int = 0
) -> bool:
    while True:
        while i < len(said) and said[i] in FREE and not (j < len(unit) and said[i] == unit[j]):
            i += 1
        while j < len(unit) and unit[j] in FREE and not (i < len(said) and said[i] == unit[j]):
            j += 1
        if i == len(said) and j == len(unit):
            return True
        if j == len(unit):
            return False
        if i < len(said) and same(said[i], unit[j]):
            i, j = i + 1, j + 1
            continue
        if STAMP.fullmatch(unit[j]) and j and unit[j - 1] == "batch":
            j += 1
            continue
        known = {n.lower(): n for n in (*names, *near)}
        if unit[j] in known:
            return any(
                refers(said[i:k], known[unit[j]], names, near) and aligned(said, unit, names, near, k, j + 1)
                for k in range(i + 1, min(i + 5, len(said)) + 1)
            )
        return False


def difference(said: list[str], unit: list[str]) -> str:
    ours, theirs = [w for w in said if w not in FREE], [w for w in unit if w not in FREE]
    for hedge in (words(NOT_VERIFIED), words(POSSIBLE_TRIGGER)):
        if theirs[: len(hedge)] == hedge and ours[: len(hedge)] != hedge:
            theirs = theirs[len(hedge) :]
            if ours == theirs:
                return CAVEAT
    if sum(w in DENIAL for w in ours) != sum(w in DENIAL for w in theirs):
        return DENIED
    extra = [w for w in ours if not any(same(w, t) for t in theirs)]
    if any(any(c.isdigit() for c in w) for w in extra):
        return AMOUNT
    if any(re.search(r"[_.\-/]", w) for w in extra):
        return OTHER
    if extra:
        return ADDED
    return LEFT_OUT if len(ours) < len(theirs) else MOVED


def said(claim: Claim) -> str:
    if claim.status is ClaimStatus.inferred:
        return f"{POSSIBLE_TRIGGER if claim.relation == 'initiated' else NOT_VERIFIED}{claim.statement}"
    return claim.statement


def limits(unit: str) -> bool:
    return bool(
        set(words(QUOTED.sub(" ", unit)))
        & {*DENIAL, "only", "suspected", "inferred", "possible", "unless", "except"}
    )


Place = tuple[int, int]


def placed(
    hits: list[list[Place]], limiting: dict[int, set[int]], path: tuple[Place, ...] = ()
) -> str | None:
    if len(path) == len(hits):
        taken: dict[int, set[int]] = {}
        for unit, part in path:
            taken.setdefault(unit, set()).add(part)
        return CAVEAT if any(limiting[unit] - parts for unit, parts in taken.items()) else None
    problem = LEFT_OUT
    for unit, part in hits[len(path)]:
        if part and not (path and path[-1][0] == unit and path[-1][1] < part):
            continue
        found = placed(hits, limiting, (*path, (unit, part)))
        if found is None:
            return None
        problem = found
    return problem


def restated(text: str, statements: Iterable[str], names: Mapping[str, str]) -> str | None:
    units = [[(s, words(s)) for s in sentences(whole)] for whole in dict.fromkeys(statements)]
    near = {n for n in names if any(n.lower() in w for unit in units for _, w in unit)}
    hits: list[list[Place]] = []
    for mine in map(words, sentences(text)):
        found = [
            (n, k)
            for n, unit in enumerate(units)
            for k, (_, theirs) in enumerate(unit)
            if aligned(mine, theirs, names, near)
        ]
        if not found:
            shared = [(len({*mine} & {*theirs}), theirs) for unit in units for _, theirs in unit if theirs]
            return difference(mine, max(shared, key=lambda pair: pair[0])[1]) if shared else ADDED
        hits.append(found)
    limiting = {n: {k for k, (whole, _) in enumerate(unit) if limits(whole)} for n, unit in enumerate(units)}
    return placed(hits, limiting) if hits else ADDED


def quotes_only(text: str, records: str, names: Mapping[str, str], near: set[str]) -> bool:
    quotes = [a or b for a, b in QUOTED.findall(text)]
    if len(quotes) != 1 or not quotes[0].strip():
        return False
    begins = re.search(rf"(?:^|[\s:;,(\[\"'“]){re.escape(quotes[0])}", records)
    lead = QUOTED.sub("", text).strip(" .:,").split()
    verb = next((k for k in range(1, len(lead)) if REPORTED.match(" ".join(lead[k:]))), None)
    if begins is None or verb is None:
        return False
    who = words(" ".join(lead[:verb]))
    plain = [w for w in who if w not in FREE]
    named = {n.lower() for n in near}
    return bool(plain) and (all(w in KIND_WORDS or w in named for w in plain))


def names_of(book: EvidenceBook, claims: Iterable[Claim] = ()) -> dict[str, str]:
    found = {view.display_name: view.resource_type for view in book.handles.values()}
    for claim in claims:
        if claim.subject and " " not in claim.subject:
            found.setdefault(claim.subject, "")
    return found


LONG = 100
OUTCOMES = {"failed": "failed", "success": "succeeded", "succeeded": "succeeded"}


def items(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for inner in value.values():
            yield from items(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from items(inner)


def record_statements(book: EvidenceBook, ident: str) -> list[str]:
    record = book.items.get(ident)
    if record is None or record.flags:
        return []
    values = record.values
    name = book.name_of(record)
    owners = [
        str(n) for n in (name, *(values.get(k) for k in ("task", "target", "table", "asset", "service"))) if n
    ]
    found = []
    for owner in dict.fromkeys(owners):
        outcome = OUTCOMES.get(str(values.get("status")).lower())
        if record.source_type == "task_run" and owner == values.get("task") and outcome:
            found.append(f"{owner} {outcome} for batch {values.get('batch')}")
        if (
            record.source_type == "deployment_event"
            and owner == values.get("target")
            and values.get("revision")
        ):
            found.append(f"{owner} deployed revision {values['revision']}")
        for item in items(values):
            if (label := item.get("name")) and item is not values:
                if record.source_type == "schema_snapshot":
                    found += [f"{owner} has {label}", f"{owner} has column {label}"]
                found += [f"{label} has {k} {v}" for k, v in item.items() if k != "name" and short(v)]
            elif item is values:
                found += [f"{owner} has {k.replace('_', ' ')} {v}" for k, v in item.items() if short(v)]
    return list(dict.fromkeys(found))


def short(value: Any) -> bool:
    return not isinstance(value, dict | list) and value not in (None, "") and len(str(value)) <= LONG


def recorded(claim: Claim, book: EvidenceBook) -> tuple[str | None, str]:
    link = "" if claim.relation in {"observed", "failed"} else claim.relation.replace("_", " ")
    text = " ".join(p for p in (claim.subject, link, claim.object) if p)
    if (
        claim.relation == "failed"
        and claim.subject
        and claim.object.lower().startswith(claim.subject.lower())
    ):
        text = claim.object
    names = names_of(book)
    reason = "no cited record states it"
    for ident in claim.supporting_ids:
        for statement in record_statements(book, ident):
            problem = restated(text, [statement], names)
            if problem is None:
                return statement, ""
            if problem == DENIED:
                reason = f"no cited record states it: {problem}"
    return None, reason


ASKING = frozenset(
    [
        "why",
        "how",
        "when",
        "where",
        "which",
        "what",
        "who",
        "whether",
        "if",
        "and",
        "so",
        "then",
        "do",
        "does",
        "did",
        "ca",
        "could",
    ]
)
WENT_WELL = frozenset(["succeeded", "passed", "completed", "finished", "worked"])


def denies(text: str, claims: Iterable[Claim], names: Mapping[str, str]) -> str | None:
    for part in sentences(text):
        mine = words(part)
        bare = [w for w in mine if w not in DENIAL and w not in ASKING]
        turned = ["failed" if w in WENT_WELL else w for w in mine if w not in ASKING]
        forms = [f for f, differs in ((bare, {*mine} & DENIAL), (turned, {*mine} & WENT_WELL)) if differs]
        for claim in claims:
            if claim.status is not ClaimStatus.established:
                continue
            for unit in sentences(claim.statement):
                theirs = words(unit)
                near = {n for n in names if n.lower() in theirs}
                if not {*theirs} & DENIAL and any(aligned(f, theirs, names, near) for f in forms):
                    return claim.claim_id
    return None

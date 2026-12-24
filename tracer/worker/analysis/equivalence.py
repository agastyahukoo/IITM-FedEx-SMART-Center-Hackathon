import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal

from tracer.domain.evidence import Evidence
from tracer.worker.analysis import facts

if TYPE_CHECKING:
    from tracer.worker.analysis.facts import FactContext

Standing = Literal["equal", "differs", "disagrees", "unknown"]
LABELS = {"currency": "currency", "type": "type", "unit": "unit", "scale": "scale", "nullable": "null policy"}

SAME_TYPE = (
    {"integer", "int", "int64", "bigint", "smallint", "tinyint", "byteint"},
    {"float", "float64"},
    {"bool", "boolean"},
    {"numeric", "decimal"},
    {"bignumeric", "bigdecimal"},
    {"record", "struct"},
)
CURRENCY = re.compile(r"[a-z]{3}|[$€£¥₹]")
PROPERTY = re.compile(
    r"(?i)\b(?:units?|scales?|scaled|currenc\w+|meanings?|semantics?|nulls?|nullab\w+|types?|precision|decimals?"
    r"|values?|amounts?|totals?|cents?|pence|penn\w+|paise|dollars?|euros?|pounds?|rupees?|minor|major|grams?|kilo\w+)\b"
)
AFFIRMED = re.compile(
    r"(?i)\b(?:do(?:es)?|did|has|have|is|are|was|were)(?:\s+not|n['’]t)\s+(?:been\s+)?"
    r"(?:chang\w*|differ\w*|convert\w*|rescal\w*|affected)|\b(?:without|no)\s+(?:any\s+)?(?:chang\w*|conver\w*|differ\w*)"
)
CHANGED = re.compile(
    r"(?i)\bnot\b|n['’]t\b|\bno longer\b|\bnever\b|\bunlike\b|\bdiffer\w*|\bchang\w*|\bconver\w*|\brescal\w*"
    r"|\bpreviously\b|\bformerly\b|\b(?:nulls?|null values) (?:are )?(?:permitted|allowed|forbidden)\b|\bmultipl\w*|\bdivid\w*|\binstead of\b|\bnow\b|\bbecame\b|\bused to\b"
)


@dataclass(frozen=True)
class Compared:
    name: str
    standing: Standing
    old: str | None = None
    new: str | None = None
    reason: str = ""

    @property
    def label(self) -> str:
        return LABELS.get(self.name, self.name)

    @property
    def undocumented(self) -> str:
        if self.reason or self.standing == "differs":
            return ""
        return " and ".join(
            s for s, v in (("the old field", self.old), ("the new field", self.new)) if v is None
        )

    def said(self) -> str:
        if self.reason:
            return self.reason
        if self.standing == "differs":
            return f"{self.label} differs: {self.old} before, {self.new} now"
        return f"{self.label} is not documented for {self.undocumented}"


def told(properties: list[Compared]) -> list[str]:
    said: list[str] = []
    for item in properties:
        same = [p.label for p in properties if p.undocumented and p.undocumented == item.undocumented]
        text = (
            f"{', '.join(same[:-1])} and {same[-1]} are not documented for {item.undocumented}"
            if len(same) > 1
            else item.said()
        )
        if text not in said:
            said.append(text)
    return said


@dataclass
class Equivalence:
    old: str | None = None
    new: str | None = None
    properties: list[Compared] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    problem: str = ""

    @property
    def standing(self) -> Literal["equivalent", "incompatible", "unproven"]:
        if any(p.standing == "differs" for p in self.properties):
            return "incompatible"
        if self.problem or not self.properties or any(p.standing != "equal" for p in self.properties):
            return "unproven"
        return "equivalent"

    @property
    def open(self) -> list[Compared]:
        return [p for p in self.properties if p.standing != "equal"]

    @property
    def reason(self) -> str:
        return "; ".join([*([self.problem] if self.problem else []), *told(self.open)])


def canonical_type(value: object) -> str | None:
    said = " ".join(str(value or "").lower().split())
    if not said or said == "unknown":
        return None
    base, _, rest = said.partition("(")
    group = next((sorted(names)[0] for names in SAME_TYPE if base.strip() in names), base.strip())
    return group + (f"({rest.replace(' ', '')}" if rest else "")


ABSENT = {
    "",
    "na",
    "n a",
    "none",
    "null",
    "unknown",
    "unspecified",
    "undefined",
    "missing",
    "tbd",
    "not applicable",
    "nan",
    "unavailable",
}


def currency_of(value: object) -> str | None:
    if not isinstance(value, str) or value.strip().lower() in ABSENT:
        return None
    return value.strip().upper() if re.fullmatch("[a-zA-Z]{3}", value.strip()) else None


def canonical_unit(value: object) -> str | None:
    said = " ".join(re.sub(r"[_\-/,]+", " ", str(value or "").lower()).split())
    return None if said in ABSENT or not isinstance(value, str) else said


def canonical_scale(value: object) -> str | None:
    said = str(value).strip().lower() if value is not None else ""
    try:
        number = Decimal(said)
        return (
            str(number.normalize())
            if number.is_finite()
            and number.adjusted() in range(-1000, 1001)
            and len(number.as_tuple().digits) <= 28
            else None
        )
    except InvalidOperation:
        return None


def canonical_null(value: object) -> str | None:
    if isinstance(value, bool):
        return "nulls allowed" if value else "no nulls"
    said = str(value or "").strip().lower()
    if said in {"nullable", "true", "yes", "optional"}:
        return "nulls allowed"
    return "no nulls" if said in {"required", "false", "no", "not null"} else None


CANONICAL = {
    "currency": currency_of,
    "type": canonical_type,
    "unit": canonical_unit,
    "scale": canonical_scale,
    "nullable": canonical_null,
}


@dataclass
class Described:
    name: str
    said: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)

    invalid: set[str] = field(default_factory=set)

    def take(self, record: dict[str, Any], source: str) -> None:
        values = dict(record)
        if values.get("nullable") is None and values.get("mode"):
            values["nullable"] = values["mode"]
        unit = canonical_unit(values.get("unit")) or ""
        code = re.fullmatch(
            r"([a-z]{3})(?: (?:cents?|dollars?|pence|pounds?|rupees?|paise|minor units?|major units?))?", unit
        )
        if code and code[1] not in {"day", "min", "sec", "ton", "lbs", "kwh"}:
            self.said.setdefault("currency", []).append((code[1].upper(), code[1].upper(), source))
        for name, canonical in CANONICAL.items():
            if name in values and canonical(values[name]) is None and name in {"currency", "scale", "unit"}:
                self.invalid.add(name)
            if name in values and (value := canonical(values[name])) is not None:
                written = value if name == "nullable" else " ".join(str(values[name]).split())
                self.said.setdefault(name, []).append((value, written, source))

    def value(self, name: str) -> str | None:
        return self.said[name][0][0] if self.said.get(name) else None

    def written(self, name: str) -> str | None:
        return self.said[name][0][1] if self.said.get(name) else None

    def dispute(self, name: str) -> str | None:
        found = {value: (text, source) for value, text, source in reversed(self.said.get(name, []))}
        if len(found) < 2:
            return None
        listed = " and ".join(f"{text} in {source}" for text, source in found.values())
        return f"the records disagree on the {LABELS[name]} of {self.name}: {listed}"


def fields_of(contract: Evidence) -> list[dict[str, Any]]:
    return [f for f in contract.values.get("fields") or [] if isinstance(f, dict) and f.get("name")]


def same_name(a: object, b: object) -> bool:
    return str(a or "").lower() == str(b or "").lower() != ""


def in_force(contracts: list[Evidence], at: datetime | None) -> list[Evidence]:
    started = [(c.event_time, c) for c in contracts if c.event_time and at and c.event_time <= at]
    latest = max((t for t, _ in started), default=None)
    return [c for t, c in started if t == latest]


def contracts_for(fc: "FactContext") -> list[Evidence]:
    table = fc.input_name()
    return [
        c
        for c in fc.book.of_type("data_contract")
        if table and same_name(c.values.get("asset") or fc.book.name_of(c), table)
    ]


def label_of(contract: Evidence) -> str:
    return f"contract version {contract.values.get('version') or contract.values.get('contract_id')} ({contract.evidence_id})"


def compared(name: str, old: Described, new: Described) -> Compared:
    a, b = old.value(name), new.value(name)
    before, now = old.written(name), new.written(name)
    if name in old.invalid or name in new.invalid:
        return Compared(name, "unknown", before, now, f"{LABELS[name]} is not documented with a valid value")
    if dispute := old.dispute(name) or new.dispute(name):
        return Compared(name, "disagrees", before, now, dispute)
    if a is None or b is None:
        return Compared(name, "unknown", before, now)
    return Compared(name, "equal" if a == b else "differs", before, now)


def compared_scale(old: Described, new: Described, unit: Compared) -> Compared:
    found = compared("scale", old, new)
    if found.reason or found.old is not None or found.new is not None:
        return found
    before, now = (None if CURRENCY.fullmatch(canonical_unit(u) or "") else u for u in (unit.old, unit.new))
    if unit.old is not None and not re.fullmatch(
        r"(?:[a-z]{3} )?(?:cents?|dollars?|pence|pounds?|rupees?|paise|minor units?|major units?|grams?|kilograms?|kg|g|mg|metres?|meters?|m|km|seconds?|s|ms|bytes?|counts?|items?|units?)",
        canonical_unit(before) or "",
    ):
        return Compared("scale", "unknown", reason="scale is not documented by a recognised unit")
    if before is None or now is None:
        return Compared("scale", "unknown", before, now)

    return Compared("scale", "equal", before, now)


def note_problem(text: str, names: set[str]) -> str | None:
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
        said = AFFIRMED.sub(" ", sentence)
        for name in names:
            said = re.sub(rf"(?i)(?<![\w]){re.escape(name)}(?![\w])", " ", said)
        if PROPERTY.search(said) and CHANGED.search(said):
            return sentence.strip()
    return None


def lost_field(fc: "FactContext", removed: set[str]) -> str | None:
    asked = fc.other("failure_references_removed_field").detail.get("fields") or []
    read = fc.other("reader_expects_removed_field").detail.get("fields") or []
    wanted = {str(n) for n in [*asked, *read]} & removed or removed
    return next(iter(wanted)) if len(wanted) == 1 else None


def changed_meaning(fc: "FactContext", name: str) -> tuple[str, list[str]]:
    failing, healthy = fc.failure(), fc.healthy_run()
    contracts = contracts_for(fc)
    current = in_force(contracts, failing.event_time if failing is not None else None)
    before = in_force(contracts, healthy.event_time if healthy is not None else None)
    sides = Described(name), Described(name)
    for described, versions in zip(sides, (before, current), strict=True):
        for contract in versions:
            for item in fields_of(contract):
                if same_name(item["name"], name):
                    described.take(item, label_of(contract))
    ids = list(dict.fromkeys(c.evidence_id for c in [*before, *current]))
    found = [compared(p, *sides) for p in ("unit", "scale", "nullable")]
    said = [p.said() for p in found if p.standing in {"differs", "disagrees"}]
    if not said:
        for contract in current:
            note = note_problem(str(contract.values.get("migration_note") or ""), {name})
            if note is not None and not re.search(r"(?i)\btypes?\b", note):
                said.append(f"a note says that something changed ({contract.evidence_id}): “{note}”")
    return "; ".join(said), ids


def equivalence(fc: "FactContext") -> Equivalence:
    pair = facts.schema_pair(fc)
    removed, added, snapshots = facts.removed_fields(fc)
    if pair is None or not removed:
        return Equivalence(problem="the schemas of the healthy and the failing batch are not both on record")
    old = lost_field(fc, removed)
    if old is None:
        return Equivalence(
            ids=snapshots, problem=f"several removed fields are in use: {', '.join(sorted(removed))}"
        )
    found = Equivalence(old=old, ids=[*snapshots])
    failing, healthy = fc.failure(), fc.healthy_run()
    at = failing.event_time if failing is not None else None
    before = healthy.event_time if healthy is not None else None
    contracts = contracts_for(fc)
    current = in_force(contracts, at)
    if not current:
        table = fc.input_name() or "the input"
        found.problem = f"no contract of {table} in force for the failing batch says what replaced {old}"
        found.ids += [c.evidence_id for c in contracts]
        return found
    named = [(c, f) for c in contracts if c.event_time and at and c.event_time <= at for f in fields_of(c)]
    active = [(c, f) for c, f in named if c in current]
    heirs = {
        str(f["name"]) for _, f in active if same_name(f.get("replaces"), old) and str(f["name"]) in added
    }
    if len(heirs) != 1:
        found.ids += [c.evidence_id for c in current]
        found.problem = (
            f"{' and '.join(sorted(heirs))} are both documented as the replacement of {old}"
            if heirs
            else f"no contract in force names an added field as the replacement of {old}"
        )
        return found
    new = found.new = next(iter(heirs))
    if any(same_name(f["name"], new) and not same_name(f.get("replaces"), old) for _, f in active):
        found.problem = "the active contracts disagree about the predecessor of " + new
        found.ids.extend(c.evidence_id for c in current)
        return found
    earlier, later = Described(old), Described(new)
    for snapshot, side, name in ((pair[0], earlier, old), (pair[1], later, new)):
        for column in snapshot.values.get("columns", []):
            if same_name(column.get("name"), name):
                side.take(column, f"the table schema ({snapshot.evidence_id})")
    for contract in current:
        for item in fields_of(contract):
            if same_name(item["name"], new):
                later.take(item, label_of(contract))
    replaced = [(c, f) for c, f in active if same_name(f["name"], new)]
    if not later.said.keys() - {"type"}:
        for contract, item in replaced[-1:]:
            later.take(item, label_of(contract))
    for contract, item in replaced:
        if isinstance(item.get("previous"), dict):
            earlier.take(item["previous"], label_of(contract))
    for contract in in_force(
        [c for c in contracts if any(same_name(f["name"], old) for f in fields_of(c))], before
    ):
        for item in fields_of(contract):
            if same_name(item["name"], old):
                earlier.take(item, label_of(contract))
        found.ids.append(contract.evidence_id)
    found.ids += [c.evidence_id for c, _ in replaced] + [c.evidence_id for c in current]
    found.ids = list(dict.fromkeys(found.ids))
    kind, unit = compared("type", earlier, later), compared("unit", earlier, later)
    found.properties = [
        kind,
        unit,
        compared_scale(earlier, later, unit),
        compared("nullable", earlier, later),
    ]
    if any("currency" in side.said or "currency" in side.invalid for side in (earlier, later)):
        found.properties.append(compared("currency", earlier, later))
    released = fc.other("producer_change_before_failure")
    linked = [e for i in released.evidence_ids if released.holds and (e := fc.book.items.get(i))]
    described = {c.evidence_id: c for c in [*current, *(c for c, _ in replaced)]}
    notes = [(c, str(c.values.get("migration_note") or "")) for c in described.values()]
    notes += [(e, str(e.values.get("summary") or "")) for e in linked if e.source_type == "deployment_event"]
    for record, text in notes:
        if (sentence := note_problem(text, {old, new})) is not None:
            found.problem = f"a note says that something changed ({record.evidence_id}): “{sentence}”"
            found.ids = list(dict.fromkeys([*found.ids, record.evidence_id]))
            break
    return found

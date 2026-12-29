import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Context, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal

from tracer.domain.evidence import Evidence
from tracer.gateway.sanitise.text import PLACEHOLDER, WITHHELD
from tracer.worker.analysis import facts

if TYPE_CHECKING:
    from tracer.worker.analysis.facts import FactContext

Standing = Literal["equal", "differs", "disagrees", "unknown", "unstated"]
LABELS = {"currency": "currency", "type": "type", "unit": "unit", "scale": "scale", "nullable": "null policy"}

BUSINESS = {
    "metric_definition": "business metric definition",
    "tax_treatment": "tax treatment",
    "adjustments": "adjustments",
    "refund_treatment": "refund treatment",
    "gross_net": "gross versus net basis",
    "grain": "grain",
    "time_basis": "time basis",
    "aggregation": "aggregation",
    "currency_conversion": "currency conversion",
    "freight_treatment": "freight treatment",
    "sign_convention": "sign convention",
}
WHEN_STATED = {"currency", "freight_treatment", "sign_convention"}
LABELS.update(BUSINESS)
LABELS["sample"] = "value for the same key"
NAMING = {
    "name",
    "replaces",
    "equivalent_to",
    "previous",
    "mode",
    "reconciliation",
    "ordinal",
    "position",
    "order",
}
NAMING |= {
    "id",
    "field_id",
    "owner",
    "status",
    "deprecated",
    "since",
    "added_in",
    "introduced",
    "version",
    "tags",
}

NOTE_TOPICS = {
    "metric_definition": r"business (?:definition|meaning)|metric definition",
    "tax_treatment": r"vat|tax(?:es)?",
    "adjustments": r"rebates?|discounts?|credits?|adjustments?",
    "refund_treatment": r"refund\w*",
    "gross_net": r"gross|net",
    "grain": r"grain|row per|per (?:order|item|customer|day)",
    "time_basis": r"time basis|time zone|(?:event|processing|settlement) time",
    "aggregation": r"aggregat\w*",
    "currency_conversion": r"exchange rates?|currency conversion",
}
BUSINESS_TOPIC = re.compile(r"(?i)\b(?:" + "|".join(NOTE_TOPICS.values()) + r")\b")
NOTE_TOPICS = NOTE_TOPICS | {
    "grain": rf"{NOTE_TOPICS['grain']}|(?<!as )per \w+",
    "freight_treatment": r"freight|carriage|postage|(?:shipping|delivery) (?:cost|charge|fee|price)s?",
    "sign_convention": r"signs?|signed|polarity|reversals?|negat\w*|invert\w*",
}
TOPICS = NOTE_TOPICS | {
    "unit": r"units?|cents?|pence|paise|dollars?|euros?|pounds?|rupees?|grams?|kilo\w+",
    "currency": r"currency|(?-i:[A-Z]{3})",
    "scale": r"scaled?|minor|major|multipl\w*|divid\w*",
}
BUSINESS_TREATMENT = re.compile(
    r"(?i)\b(?:includ\w*|exclud\w*|before|after|pre|post|without|withheld|deduct\w*|subtract\w*|"
    r"add\w*|factor\w*|appl\w*|per|raw|sum|average|converted)\b|\b(?:part of|leaves? out|bakes? in)\b|"
    r"\b(?:tax|vat)[ -](?:inclusive|exclusive|free)\b"
)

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

EARLIER = r"old|older|previous|prior|former|earlier|original|legacy|retired|outgoing"
LATER = r"new|newer|current|latest|replacement|incoming"
FIELD_NOUN = r"field|column|value|name|amount|total|figure|number|measure|metric|version|definition|one"
SIDE = {
    "old": re.compile(rf"(?i)\b(?:{EARLIER})\s+(?:{FIELD_NOUN})s?\b|\bthe (?:former|first)\b"),
    "new": re.compile(rf"(?i)\b(?:{LATER})\s+(?:{FIELD_NOUN})s?\b|\bthe (?:replacement|latter|second)\b"),
}
PRONOUN = re.compile(r"(?i)^\W*(?:it|its|they|their)\b")
JOINT = re.compile(
    r"(?i)(\s*[;,:]\s*(?:(?:and|but|while|whereas|although|though|yet)\s+)?|\s+(?:and|but|while|whereas|although|though|yet)\s+)"
)
BOTH = re.compile(
    r"(?i)^\W*(?:both(?:\s+(?:of\s+)?(?:the\s+)?(?:two\s+)?(?:fields|columns|versions|values|names|amounts))?"
    r"|the\s+two\s+(?:fields|columns|versions|values|names|amounts))\s+(?:(?:still|also|always|continue\s+to)\s+)?"
)
QUALIFIER = re.compile(
    r"""(?ix)
    with | without | except\w* | unless | for | when\w* | where\w* | if | on | before | after | until | since | by | from | to
    | at | during | than | or | depending | only | but | not | no | never | opposite | rever\w* | invert\w* | negat\w*
    | swap\w* | separate\w* | own | each | either | neither | one | other | another | former | latter | first | second
    | respective\w* | differ\w* | distinct | unequal | incompatib\w* | inconsisten\w* | unrelated | unlike | versus | vs
    | now | previously | then | half | double | times | rather | partly | sometimes | usually | mostly | some | in | as | of
    """
)
WORD = re.compile(r"[^\W_][\w'’-]*")
STATED_IN = re.compile(
    r"(?i)^(?:are|remain|stay|is)\s+(?:(?:stored|expressed|measured|stated|recorded|held|given|reported|kept)\s+)?(?:in|as)\s+(?=\S)"
)
USES = re.compile(r"(?i)^(?:use|store|record|report|carry)\s+(?=\S)")
TREATS = re.compile(r"(?i)^(?:include|exclude|omit)\s+(?=\S)")
HOLDS = re.compile(
    r"(?i)^(?:hold|contain|store|record|represent|measure|count|describe|mean|(?:have|share|keep)\s+the\s+same)\s+(?=\S)"
)
PER_ROW = re.compile(r"(?i)^(?:are|hold|have)\s+(?:one\s+(?:row|value)\s+)?per\s+(?=\S)")
ALIKE = re.compile(
    r"(?i)^(?:are|remain|stay)\s+(?:the\s+same|equal|identical|equivalent|unchanged|gross|net|nullable|required)\W*$"
)
UNIT_WORD = re.compile(r"(?i)^(?:the|same|whole|integer|standard|a|single)$")
STRUCTURE = re.compile(
    r"(?i)(?<!\bas )\bper\s+\w+|\b(?:signs?|signed|polarity|negat\w*|invert\w*|opposite|reversals?)\b"
)
SAME_PHRASE = re.compile(
    r"(?i)\bsame\s+(?:unit|currency|scale|type)\s*\([^)]*\)|\bno longer\b|\bnames? (?:was |has )?changed\b"
    r"|\bsame\s+(?:business\s+)?(?:meaning|definition|semantics)\b"
    r"|\b(?:meanings?|definitions?|semantics) (?:is|are|remains?|stays?) (?:unchanged|the same|identical)\b"
)
WHEN = re.compile(
    r"(?i)\b(?:version|release|revision|v)\s*[\w.-]*\d[\w.-]*|\b\d{4}-\d\d-\d\d(?:[t ][\d:.]+z?)?|\b\d+(?:\.\d+)*\b"
)
NEUTRAL = re.compile(
    r"""(?ix)
    an? | the | this | that | these | those | is | are | was | were | be | been | being | has | have | had | will
    | and | or | of | to | from | as | in | into | on | by | for | at | with | now | still | only | simply | just | also
    | fields? | columns? | nam(?:e|es|ed|ing) | values? | renam(?:e|es|ed|ing) | replac(?:e|es|ed|ement) | called | known
    | same | unchanged | identical | equals? | equivalent | (?:stay|remain|keep)(?:s|ed)? | kept
    | units? | scales? | types? | currency | nulls? | policy
    | emit(?:s|ted|ting)? | publish(?:es|ed)? | sends? | sent | ship(?:s|ped)? | introduced? | added | available | present
    | exposed | gone | removed | dropped | retired | deprecated | discontinued | absent | missing | instead | place
    | old | older | new | newer | previous | prior | former | earlier | original | current | latest
    | standards? | conventions? | clarity | consistency | follows? | match(?:es)?
    | orders? | events? | table | feed | source | schema | contract | producer | service | release | version | revision
    | since | start(?:s|ing)? | effective | batch(?:es)? | us(?:e|es|ing) | reads? | readers? | consumers? | should | must
    | switch | move | update
    """
)
NEW_PROPERTY = re.compile(
    r"(?i)\b(?:new|different|another|other)\s+(?:business\s+)?(?:units?|scales?|types?|currency|nulls?|values|meanings?|definitions?|semantics)\b"
)
VALUE_TREATMENT = re.compile(
    r"(?i)\b(?:includ\w*|exclud\w*|inclusive|exclusive|without|withheld|deduct\w*|subtract\w*|factor\w* in|converted"
    r"|gross|net of|sum of|average|before|after|excl|incl)\b|\bpart of the\b"
)


@dataclass(frozen=True)
class Compared:
    name: str
    standing: Standing
    old: str | None = None
    new: str | None = None
    reason: str = ""
    source_ids: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return LABELS.get(self.name, self.name)

    @property
    def undocumented(self) -> str:
        if self.reason or self.standing != "unknown":
            return ""
        return " and ".join(
            s for s, v in (("the old field", self.old), ("the new field", self.new)) if v is None
        )

    def said(self) -> str:
        if self.reason:
            return self.reason
        if self.standing == "unstated":
            return f"{self.label} is not stated for either field"
        if self.standing == "differs":
            old, new = (f"“{v}”" if self.name in BUSINESS else v for v in (self.old, self.new))
            return f"{self.label} differs: {old} before, {new} now"
        return f"{self.label} is not documented for {self.undocumented}"


def told(properties: list[Compared]) -> list[str]:
    said: list[str] = []
    unstated = [p.label for p in properties if p.standing == "unstated" and not p.reason]
    if unstated:
        said.append(f"the records do not state the {' or '.join(unstated)} of either field")
    for item in properties:
        if item.standing == "unstated" and not item.reason:
            continue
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
    superseded_ids: list[str] = field(default_factory=list)

    @property
    def standing(self) -> Literal["equivalent", "lineage", "incompatible", "unproven"]:
        if any(p.standing == "differs" for p in self.properties):
            return "incompatible"
        if (
            self.problem
            or not self.properties
            or any(p.standing not in {"equal", "unstated"} for p in self.properties)
        ):
            return "unproven"
        return "lineage" if self.open else "equivalent"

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


def canonical_business(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or WITHHELD in value
        or "[FLAGGED-TEXT-" in value
        or PLACEHOLDER.search(value)
    ):
        return None
    normalized = value.strip()
    return normalized if normalized.casefold() not in ABSENT else None


CANONICAL = {
    "currency": currency_of,
    "type": canonical_type,
    "unit": canonical_unit,
    "scale": canonical_scale,
    "nullable": canonical_null,
    **dict.fromkeys(BUSINESS, canonical_business),
}


@dataclass
class Described:
    name: str
    said: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)

    invalid: set[str] = field(default_factory=set)
    sources: dict[str, list[str]] = field(default_factory=dict)

    def take(self, record: dict[str, Any], source: str, evidence_id: str) -> None:
        values = dict(record)
        if values.get("nullable") is None and values.get("mode"):
            values["nullable"] = values["mode"]
        unit = canonical_unit(values.get("unit")) or ""
        code = re.fullmatch(
            r"([a-z]{3})(?: (?:cents?|dollars?|pence|pounds?|rupees?|paise|minor units?|major units?))?", unit
        )
        if code and code[1] not in {"day", "min", "sec", "ton", "lbs", "kwh"}:
            self.said.setdefault("currency", []).append((code[1].upper(), code[1].upper(), source))
            self.sources.setdefault("currency", []).append(evidence_id)
        for name, canonical in CANONICAL.items():
            if name not in values:
                continue
            self.sources.setdefault(name, []).append(evidence_id)
            value = canonical(values[name])
            if value is None:
                self.invalid.add(name)
            else:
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
    ids = tuple(dict.fromkeys([*old.sources.get(name, []), *new.sources.get(name, [])]))
    reason = ""
    standing: Standing
    if dispute := old.dispute(name) or new.dispute(name):
        standing, reason = "disagrees", dispute
    elif name in old.invalid or name in new.invalid:
        standing, reason = "unknown", f"{LABELS[name]} is missing, ambiguous or masked in a source record"
    elif a is None or b is None:
        standing = "unknown"
    else:
        standing = "equal" if a == b else "differs"
    if standing == "equal":
        reason = f"both fields document {LABELS[name]} as {now}"
    return Compared(name, standing, before, now, reason, ids)


def compared_scale(old: Described, new: Described, unit: Compared) -> Compared:
    found = compared("scale", old, new)
    if found.reason or found.old is not None or found.new is not None:
        return found
    before, now = (None if CURRENCY.fullmatch(canonical_unit(u) or "") else u for u in (unit.old, unit.new))
    if unit.old is not None and not re.fullmatch(
        r"(?:[a-z]{3} )?(?:cents?|dollars?|pence|pounds?|rupees?|paise|minor units?|major units?|grams?|kilograms?|kg|g|mg|metres?|meters?|m|km|seconds?|s|ms|bytes?|counts?|items?|units?)",
        canonical_unit(before) or "",
    ):
        return Compared(
            "scale",
            "unknown",
            reason="scale is not documented by a recognised unit",
            source_ids=unit.source_ids,
        )
    if before is None or now is None:
        return Compared("scale", "unknown", before, now, source_ids=unit.source_ids)

    return Compared(
        "scale", "equal", before, now, "both fields use the same documented unit scale", unit.source_ids
    )


def mentions(text: str, old: str | None, new: str | None) -> set[str]:
    found = {side for side, pattern in SIDE.items() if pattern.search(text)}
    for side, name in (("old", old), ("new", new)):
        if name and re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", text):
            found.add(side)
    return found


def unread_words(text: str, names: set[str]) -> list[str]:
    said = AFFIRMED.sub(" ", SAME_PHRASE.sub(" ", text))
    for name in names:
        said = re.sub(rf"(?i)(?<!\w)(?:[\w-]+\.)*{re.escape(name)}(?!\w)", " ", said)
    return [
        w for w in re.findall(r"[^\W\d_][\w'’-]*|[%$€£¥₹]", WHEN.sub(" ", said)) if not NEUTRAL.fullmatch(w)
    ]


def plain_words(text: str, limit: int) -> list[str]:
    if not re.fullmatch(r"[\w\s'’-]+[.!?]?", text.strip()):
        return []
    words = WORD.findall(text)
    return words if len(words) <= limit and not any(QUALIFIER.fullmatch(w) for w in words) else []


def shared_predicate(text: str) -> bool:
    text = text.strip()
    if ALIKE.match(text):
        return True
    for lead in (STATED_IN, USES):
        if (
            (found := lead.match(text))
            and (words := plain_words(text[found.end() :], 5))
            and all(
                re.fullmatch(r"[A-Z]{3}", w) or PROPERTY.fullmatch(w) or UNIT_WORD.fullmatch(w) for w in words
            )
        ):
            return True
    return any(
        (found := lead.match(text)) is not None and bool(plain_words(text[found.end() :], 5))
        for lead in (TREATS, HOLDS, PER_ROW)
    )


@dataclass(frozen=True)
class SentenceRead:
    shared: tuple[str, ...] = ()
    unsettled: tuple[str, ...] = ()
    affirmed: bool = False


def read_sentence(sentence: str, names: set[str]) -> SentenceRead:
    affirmed = AFFIRMED.search(sentence) is not None
    if affirmed and all(PROPERTY.fullmatch(w) for w in unread_words(sentence, names)):
        return SentenceRead(affirmed=True)
    parts = ["", *JOINT.split(sentence)]
    shared: list[str] = []
    unsettled: list[str] = []
    following = listing = False
    for joint, clause in zip(parts[::2], parts[1::2], strict=True):
        if not clause.strip():
            continue
        subject = BOTH.match(clause)
        said = clause[subject.end() :] if subject else clause
        named = any(re.search(rf"(?i)(?<!\w){re.escape(n)}(?!\w)", clause) for n in names)
        named = named or any(side.search(clause) for side in SIDE.values())
        joined = following and re.fullmatch(r"(?i)\W*and\s*", joint) is not None
        settled = (
            not named
            and (subject is not None or joined)
            and (
                shared_predicate(said)
                or (joined and listing and subject is None and bool(plain_words(said, 2)))
            )
        )
        if settled:
            shared.append(clause.strip(" ."))
            listing = TREATS.match(said.strip()) is not None or (listing and joined)
        elif unread_words(clause, names):
            unsettled.append(clause.strip())
        following = settled
    return SentenceRead(tuple(shared), tuple(unsettled), affirmed)


CURRENCIES = {
    *(
        "AED",
        "AUD",
        "BRL",
        "CAD",
        "CHF",
        "CNY",
        "CZK",
        "DKK",
        "EUR",
        "GBP",
        "HKD",
        "HUF",
        "IDR",
        "ILS",
        "INR",
    ),
    *(
        "JPY",
        "KRW",
        "MXN",
        "MYR",
        "NOK",
        "NZD",
        "PHP",
        "PLN",
        "SAR",
        "SEK",
        "SGD",
        "THB",
        "TRY",
        "TWD",
        "USD",
    ),
    *("VND", "ZAR"),
}
CURRENCY_WORDS = {
    "EUR": r"euros?|€",
    "GBP": r"pence|sterling|£",
    "INR": r"rupees?|paise|₹",
    "JPY": r"yen",
    "USD": r"us dollars?",
}
MINOR = re.compile(
    r"(?i)\b(?:cents?|pence|penn(?:y|ies)|paise|minor(?!\s+(?:release|version|change|update|revision)))\b"
)
MAJOR = re.compile(
    r"(?i)\b(?:dollars?|euros?|pounds?|rupees?|major(?!\s+(?:release|version|change|update|revision)))\b"
)
TAKES_IN = re.compile(r"(?i)\b(?:includ\w*|inclusive|gross|after adding|with)\b")
LEAVES_OUT = re.compile(r"(?i)\b(?:exclud\w*|exclusive|without|omit\w*|net of|free of|before)\b")


def currencies_in(text: str) -> set[str]:
    codes = set(re.findall(r"\b[A-Z]{3}\b", text)) & CURRENCIES
    lowered = text.lower()
    return codes | {
        code
        for code, words in CURRENCY_WORDS.items()
        if re.search(rf"(?<!\w)(?:{words}|{code.lower()})(?!\w)", lowered)
    }


def one_of(text: str, first: re.Pattern[str], second: re.Pattern[str]) -> str | None:
    found = [bool(first.search(text)), bool(second.search(text))]
    return None if found[0] == found[1] else ("first" if found[0] else "second")


def clause_conflicts(item: Compared, clause: str) -> bool:
    documented = " ".join(v for v in (item.old, item.new) if v)
    if item.standing != "equal" or not documented:
        return False
    if item.name in MONEY:
        said, held = currencies_in(clause), currencies_in(documented)
        size, kept = (one_of(text, MINOR, MAJOR) for text in (clause, documented))
        return bool(said and held and said != held) or None not in (size, kept) and size != kept
    if item.name == "nullable":
        claimed = one_of(clause, re.compile(r"(?i)\bnullable\b"), re.compile(r"(?i)\brequired\b"))
        return claimed is not None and (claimed == "first") != (item.new == "nulls allowed")
    if item.name in BUSINESS and re.search(rf"(?i)\b(?:{TOPICS[item.name]})\b", clause):
        says, holds = (one_of(text, TAKES_IN, LEAVES_OUT) for text in (clause, documented))
        return None not in (says, holds) and says != holds
    return False


MONEY = {"unit", "currency", "scale"}


def note_conflicts(properties: list[Compared], text: str, old: str, new: str, others: set[str]) -> list[str]:
    said = shared_facts(text, old, new)
    for sentence in sentences(text):
        elsewhere = any(re.search(rf"(?i)(?<!\w){re.escape(n)}(?!\w)", sentence) for n in others)
        if elsewhere and not mentions(sentence, old, new):
            continue
        if any(item.name in MONEY and clause_conflicts(item, sentence) for item in properties):
            said.append(sentence)
    return list(dict.fromkeys(said))


def names_of(old: str | None, new: str | None) -> set[str]:
    return {n for n in (old, new) if n}


def field_claim(sentence: str, old: str | None, new: str | None) -> bool:
    if NEW_PROPERTY.search(sentence):
        return True
    read = read_sentence(sentence, names_of(old, new))
    if not read.unsettled:
        return False
    if read.shared or mentions(sentence, old, new) or PRONOUN.search(sentence) or BOTH.search(sentence):
        return True
    left = "; ".join(read.unsettled)
    if STRUCTURE.search(left) or (read.affirmed and VALUE_TREATMENT.search(left)):
        return True
    return bool(VALUE_TREATMENT.search(sentence)) and bool(PROPERTY.search(sentence))


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?;])\s+|\n+", text) if s.strip()]


def note_remark(text: str, old: str, new: str) -> str | None:
    return next((s for s in sentences(text) if read_sentence(s, {old, new}).unsettled), None)


def shared_facts(text: str, old: str, new: str) -> list[str]:
    return [clause for s in sentences(text) for clause in read_sentence(s, {old, new}).shared]


def statement_problem(text: str, old: str, new: str) -> str | None:
    return note_problem(text, {old, new}) or next(
        (s for s in sentences(text) if field_claim(s, old, new)), None
    )


def note_problem(text: str, names: set[str]) -> str | None:
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
        read = read_sentence(sentence, names)
        if read.shared and not read.unsettled:
            continue
        said = AFFIRMED.sub(" ", " ; ".join(read.unsettled) if read.shared else sentence)
        for name in names:
            said = re.sub(rf"(?i)(?<![\w]){re.escape(name)}(?![\w])", " ", said)
        if WITHHELD in said or "[FLAGGED-TEXT-" in said or PLACEHOLDER.search(said):
            return "part of the source note was masked"
        if BUSINESS_TOPIC.search(said) and (BUSINESS_TREATMENT.search(said) or CHANGED.search(said)):
            return sentence.strip()
        if PROPERTY.search(said) and CHANGED.search(said):
            return sentence.strip()
    return None


NUMBER_TYPES = {canonical_type(name) for name in ("integer", "float64", "numeric", "bignumeric")}
MASKED = ("[FLAGGED-TEXT-", WITHHELD)
LEAF_LIMIT, DEPTH_LIMIT = 200, 6


def masked(text: str) -> bool:
    return PLACEHOLDER.search(text) is not None or any(mark in text for mark in MASKED)


def absent(text: str) -> bool:
    said = " ".join(re.sub(r"[_\-/.]+", " ", text.casefold()).split())
    return said in ABSENT or said.startswith("not ")


WHOLE = re.compile(r"(?:big|small|tiny|byte|medium)?int(?:eger|\d+)?|long|short")
INTEGER_BITS = {"int8": 8, "int16": 16, "int32": 32}
EXACT_FLOAT = 2**53


def exactly(number: Decimal) -> str:
    return f"{number.normalize(Context(prec=max(1, len(number.as_tuple().digits)))):f}"


def misfit(number: Decimal, kind: str | None) -> str:
    base, _, rest = (kind or "").partition("(")
    whole = number == number.to_integral_value()
    if WHOLE.fullmatch(base):
        if not whole:
            return "is not a whole number, although the column holds integers"
        limit = Decimal(2) ** (INTEGER_BITS.get(base, 64) - 1)
        return "" if -limit <= number < limit else "does not fit in the declared integer type"
    if sized := re.fullmatch(r"(\d+)(?:,(\d+))?\)", rest):
        precision, scale = int(sized[1]), int(sized[2] or 0)
        _, digits, exponent = Decimal(exactly(number)).as_tuple()
        decimals = max(0, -int(exponent))
        if decimals > scale or max(0, len(digits) + int(exponent)) > precision - scale:
            return f"does not fit in the declared type {kind}"
    return ""


def sample_value(value: object, numeric: bool, kind: str | None = None) -> tuple[str | None, str]:
    if value is None:
        return None, "is missing"
    if isinstance(value, dict | list):
        return None, "is not a single value"
    if isinstance(value, bool):
        return (None, "is not a number") if numeric else (str(value).lower(), "")
    said = " ".join(str(value).split())
    if absent(said):
        return None, f"is the placeholder “{said}”" if said else "is empty"
    if masked(said):
        return None, "was masked"
    try:
        number = Decimal(said)
    except InvalidOperation:
        return (None, "is not a number") if numeric else (said, "")
    if not number.is_finite() or abs(number.adjusted()) > 40:
        return None, "is not a finite number"
    if isinstance(value, float) and abs(value) >= EXACT_FLOAT:
        return None, "is too large to have been recorded exactly"
    if wrong := misfit(number, kind):
        return None, wrong
    return exactly(number), ""


def sample_rows(
    rows: list[Any], numeric: bool, kinds: tuple[str | None, ...]
) -> tuple[dict[str, tuple[str, str]], list[str]]:
    read: dict[str, tuple[str, str]] = {}
    faults: list[str] = []
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            faults.append(f"row {number} is not a record with a key and both values")
            continue
        key = row.get("key")
        text = "" if isinstance(key, bool | dict | list | float) or key is None else str(key).strip()
        if not text or absent(text) or any(mark in text for mark in MASKED):
            faults.append(f"row {number} has no usable key")
            continue
        sides = [
            (side, *sample_value(row.get(side), numeric, kind))
            for side, kind in zip(("old", "new"), kinds, strict=True)
        ]
        if wrong := [f"its {side} value {why}" for side, value, why in sides if value is None]:
            faults.append(f"row {number}: {' and '.join(wrong)}")
            continue
        pair = (str(sides[0][1]), str(sides[1][1]))
        if read.setdefault(text, pair) != pair:
            faults.append(f"row {number} repeats the key {text} with other values")
    return read, faults


def sampled(
    contract: Evidence, item: dict[str, Any], old: str, new: str, kinds: tuple[str | None, ...]
) -> Compared | None:
    rows = item.get("reconciliation")
    if rows is None:
        return None
    ids = (contract.evidence_id,)
    if not isinstance(rows, list) or not rows:
        reason = "a reconciliation sample was supplied, but it holds no rows that can be read"
        return Compared("sample", "unknown", reason=reason, source_ids=ids)
    numbers = any(
        isinstance(v, int | float) and not isinstance(v, bool)
        for row in rows
        if isinstance(row, dict)
        for v in (row.get("old"), row.get("new"))
    )
    numeric = numbers or any(k is not None and k.partition("(")[0] in NUMBER_TYPES for k in kinds)
    read, faults = sample_rows(rows, numeric, kinds)
    more = f" and {len(faults) - 3} more" if len(faults) > 3 else ""
    unusable = f"{len(faults)} of {len(rows)} rows cannot be used: {'; '.join(faults[:3])}{more}"
    apart = [(key, before, now) for key, (before, now) in read.items() if before != now]
    if apart:
        key, before, now = apart[0]
        return Compared(
            "sample",
            "differs",
            before,
            now,
            f"the reconciliation sample does not match for {len(apart)} of {len(read)} keys: "
            f"for {key}, {old} was {before} and {new} is {now}" + (f"; {unusable}" if faults else ""),
            ids,
        )
    if faults:
        return Compared(
            "sample", "unknown", reason=f"the reconciliation sample is incomplete: {unusable}", source_ids=ids
        )
    count = f"{len(read)} sampled key{'s' if len(read) > 1 else ''}"
    return Compared("sample", "equal", reason=f"both fields hold the same value for {count}", source_ids=ids)


class TooDeep(ValueError):
    pass


def leaf(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return str(value).lower()
    said = " ".join(str(value).split())
    try:
        number = Decimal(said)
        return exactly(number) if number.is_finite() and abs(number.adjusted()) <= 40 else said
    except InvalidOperation:
        return said


UNORDERED = re.compile(
    r"includ|exclud|exempt|omit|contain|cover|allow|permit|accept|component|tag|adjustment|member|countr|currenc|categor"
)
ORDERED = re.compile(r"first|last|order|preced|priorit|fallback|coalesce|sequence|step|then|rank|prefer")
STEP = " → "


def unordered(path: str) -> bool:
    name = path.rpartition(".")[2]
    return UNORDERED.search(name) is not None and not ORDERED.search(name)


def flattened(value: object, path: str = "", depth: int = 0) -> dict[str, str]:
    if depth > DEPTH_LIMIT:
        raise TooDeep
    if isinstance(value, dict):
        found: dict[str, str] = {}
        for key, inner in value.items():
            name = " ".join(str(key).casefold().replace("_", " ").split())
            for where, said in flattened(inner, f"{path}.{name}" if path else name, depth + 1).items():
                if found.setdefault(where, said) != said:
                    raise TooDeep
        if len(found) > LEAF_LIMIT:
            raise TooDeep
        return found or {path: "{}"}
    if isinstance(value, list):
        if len(value) > LEAF_LIMIT:
            raise TooDeep
        listed = [
            json.dumps(flattened(v, path, depth + 1), sort_keys=True).casefold()
            if isinstance(v, dict | list)
            else leaf(v)
            for v in value
        ]
        return {path: ", ".join(sorted(listed)) if unordered(path) else STEP.join(listed)}
    return {path: leaf(value)}


Rows = list[tuple[str, dict[str, Any]]]


def nested_keys(*sides: Rows) -> list[str]:
    known = NAMING | set(CANONICAL)
    return sorted(
        {k for rows in sides for _, item in rows for k, v in item.items() if isinstance(v, dict | list)}
        - known
    )


def reordered(before: set[str], now: set[str]) -> bool:
    if len(before) != 1 or len(now) != 1:
        return False
    a, b = (next(iter(side)).casefold().split(STEP) for side in (before, now))
    return a != b and len(a) > 1 and sorted(a) == sorted(b)


def nested_apart(key: str, earlier: Rows, later: Rows, old: str, new: str) -> Compared | None:
    label = key.replace("_", " ")
    ids = tuple(dict.fromkeys(i for i, item in [*earlier, *later] if item.get(key) is not None))
    sides: list[dict[str, set[str]]] = []
    for rows in (earlier, later):
        found: dict[str, set[str]] = {}
        for _, item in rows:
            if item.get(key) is None:
                continue
            try:
                for path, said in flattened(item[key], key.replace("_", " ")).items():
                    path = path.removeprefix(key.replace("_", " ")).removeprefix(".")
                    for name in (old, new):
                        said = re.sub(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", "the field", said)
                    found.setdefault(path, set()).add(said)
            except (TooDeep, RecursionError):
                reason = f"the {label} are too large or too deep to compare"
                return Compared(key, "unknown", reason=reason, source_ids=ids)
        sides.append(found)
    before, now = sides
    if not before or not now:
        reason = f"the {label} are documented for {old if before else new} only"
        return Compared(key, "unknown", reason=reason, source_ids=ids)
    apart: list[str] = []
    open_: list[str] = []
    for path in sorted(before.keys() | now.keys()):
        a, b = before.get(path), now.get(path)
        where = path.replace(".", ", ") or label
        if a is None or b is None:
            side, values = (old, a) if a is not None else (new, b)
            open_.append(
                f"{where} is “{min(values or {'none'})}” for {side} and not documented for the other"
            )
        elif any(absent(v) or masked(v) for v in a | b):
            open_.append(f"{where} is not readable for both fields")
        elif reordered(a, b):
            said = f"{where} lists the same items in another order: “{min(a)}” before, “{min(b)}” now"
            (apart if ORDERED.search(path or label) else open_).append(said)
        elif len(a) > 1 or {v.casefold() for v in a} != {v.casefold() for v in b}:
            apart.append(f"{where} was “{min(a)}” and is “{min(b)}”")
    if not apart and not open_:
        return None
    said_apart = "; ".join([*apart, *open_][:4])
    reason = f"the {label} {'differ' if apart else 'cannot be matched'}: {said_apart}"
    return Compared(key, "disagrees" if apart else "unknown", reason=reason, source_ids=ids)


def described_apart(earlier: Rows, later: Rows, old: str, new: str) -> list[Compared]:
    nested = nested_keys(earlier, later)
    known = NAMING | set(CANONICAL) | set(nested)

    def gather(rows: Rows) -> dict[str, dict[str, list[str]]]:
        found: dict[str, dict[str, list[str]]] = {}
        for ident, item in rows:
            for key, value in item.items():
                if key in known or value is None:
                    continue
                said = " ".join(str(value).split())
                for name in (old, new):
                    said = re.sub(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", "the field", said)
                if said.casefold() not in ABSENT:
                    found.setdefault(key, {}).setdefault(said, []).append(ident)
        return found

    before, now = gather(earlier), gather(later)
    found = [c for key in nested if (c := nested_apart(key, earlier, later, old, new)) is not None]
    for key in sorted(before.keys() | now.keys()):
        a, b = before.get(key, {}), now.get(key, {})
        ids = tuple(dict.fromkeys(i for side in (a, b) for listed in side.values() for i in listed))
        label = key.replace("_", " ")
        if {v.casefold() for v in a} == {v.casefold() for v in b} and len(a) == 1:
            continue
        if a and b:
            reason = f"the {label} differs: “{next(iter(a))}” before, “{next(iter(b))}” now"
            found.append(Compared(key, "disagrees", next(iter(a)), next(iter(b)), reason, ids))
        else:
            side, said = (old, next(iter(a))) if a else (new, next(iter(b)))
            reason = f"only {side} has a {label}: “{said}”"
            blocks = field_claim(f"the {'old' if a else 'new'} field {said}", old, new) and bool(
                VALUE_TREATMENT.search(said)
            )
            found.append(Compared(key, "disagrees" if blocks else "unstated", reason=reason, source_ids=ids))
    return found


TABLE_RULES = re.compile(r"(?i)rule|definition|semantic|meaning|polic|treatment|convention|constraint|caveat")
TABLE_FIELD = "the field"


def spaced(name: str) -> str:
    return " ".join(name.casefold().replace("_", " ").split())


def about_other(path: str, said: str, others: set[str], old: str, new: str) -> bool:
    parts = {part for part in path.split(".") if part in others}
    return bool(parts) and not mentions(said, old, new)


def table_rules(
    contracts: list[Evidence], old: str, new: str, columns: set[str]
) -> dict[str, dict[str, dict[str, list[str]]]]:
    others = {spaced(name) for name in columns} - {spaced(old), spaced(new)}
    found: dict[str, dict[str, dict[str, list[str]]]] = {}
    for contract in contracts:
        for key, value in contract.values.items():
            if value is None or not (key in BUSINESS or TABLE_RULES.search(key)):
                continue
            for path, said in flattened(value, spaced(key)).items():
                if absent(said) or about_other(path, said, others, old, new):
                    continue
                where = ".".join(
                    TABLE_FIELD if part in {spaced(old), spaced(new)} else part for part in path.split(".")
                )
                rules = found.setdefault(key, {}).setdefault(where, {})
                rules.setdefault(said, []).append(contract.evidence_id)
    return found


def neutral_names(said: str, old: str, new: str) -> str:
    for name in (old, new):
        said = re.sub(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", TABLE_FIELD, said)
    return said.casefold()


def one_sided(where: str, said: str, only: str, old: str, new: str) -> tuple[Standing, str]:
    text = f"{where.replace('.', ', ')}: “{said}”"
    if masked(said):
        return "unknown", f"the {only} contract has a rule that was masked ({where.replace('.', ', ')})"
    if only == "current" and statement_problem(said, old, new):
        return "disagrees", f"only the current contract states {text}"
    if (
        TABLE_FIELD in where
        or mentions(said, old, new)
        or any(p.search(f"{where} {said}") for p in (BUSINESS_TOPIC, VALUE_TREATMENT, STRUCTURE, ORDERED))
    ):
        other = "earlier" if only == "current" else "current"
        return "unknown", f"only the {only} contract states {text}, and the {other} one does not mention it"
    return "unstated", f"only the {only} contract states {text}"


def table_apart(
    earlier: list[Evidence], later: list[Evidence], old: str, new: str, columns: set[str]
) -> list[Compared]:
    try:
        before, now = table_rules(earlier, old, new, columns), table_rules(later, old, new, columns)
    except (TooDeep, RecursionError):
        every = tuple(c.evidence_id for c in [*earlier, *later])
        reason = "for the whole table, the rules are too large or too deep to compare"
        return [Compared("table_rules", "unknown", reason=reason, source_ids=every)]
    found: list[Compared] = []
    for key in sorted(before.keys() | now.keys()):
        said: list[tuple[Standing, str]] = []
        ids: dict[str, None] = {}
        for where in sorted(before.get(key, {}).keys() | now.get(key, {}).keys()):
            a, b = before.get(key, {}).get(where, {}), now.get(key, {}).get(where, {})
            if {neutral_names(v, old, new) for v in a} == {neutral_names(v, old, new) for v in b} and len(
                a
            ) == 1:
                continue
            ids |= dict.fromkeys(i for side in (a, b) for listed in side.values() for i in listed)
            if a and b:
                was, is_ = min(a), min(b)
                same_items = reordered(set(a), set(b)) and not ORDERED.search(where)
                standing: Standing = "unknown" if same_items or masked(was + is_) else "disagrees"
                said.append((standing, f"{where.replace('.', ', ')} was “{was}” and is “{is_}”"))
            else:
                only, text = ("earlier", min(a)) if a else ("current", min(b))
                said.append(one_sided(where, text, only, old, new))
        if said:
            worst = min((s for s, _ in said), key=("disagrees", "unknown", "unstated").index)
            reason = f"for the whole table, {'; '.join(text for _, text in said[:4])}"
            found.append(Compared(f"table_{key}", worst, reason=reason, source_ids=tuple(ids)))
    return found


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
                    described.take(item, label_of(contract), contract.evidence_id)
    ids = list(dict.fromkeys(c.evidence_id for c in [*before, *current]))
    found = [compared(p, *sides) for p in ("unit", "scale", "nullable", *BUSINESS)]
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
    prior = in_force(contracts, before)
    found.superseded_ids = [
        c.evidence_id for c in contracts if c.event_time and at and c.event_time <= at and c not in current
    ]
    if not current:
        table = fc.input_name() or "the input"
        found.problem = f"no contract of {table} in force for the failing batch says what replaced {old}"
        found.ids += [c.evidence_id for c in contracts]
        return found
    active = [(c, f) for c in current for f in fields_of(c)]
    historical = [(c, f) for c in prior for f in fields_of(c) if same_name(f["name"], old)]
    definition = {canonical_business(f.get("metric_definition")) for _, f in historical}
    definition.discard(None)
    heirs = {
        str(f["name"])
        for _, f in active
        if str(f["name"]) in added
        and (
            same_name(f.get("replaces"), old)
            or same_name(f.get("equivalent_to"), old)
            or (len(definition) == 1 and canonical_business(f.get("metric_definition")) in definition)
        )
    }
    found.ids = list(dict.fromkeys([*found.ids, *(c.evidence_id for c in [*prior, *current])]))
    if len(heirs) != 1:
        found.problem = (
            f"{' and '.join(sorted(heirs))} are both documented as the replacement of {old}"
            if heirs
            else f"no contract in force establishes a replacement mapping for {old}"
        )
        return found
    new = found.new = next(iter(heirs))
    replaced = [(c, f) for c, f in active if same_name(f["name"], new)]
    if any(
        f.get(key) is not None and not same_name(f[key], old)
        for _, f in replaced
        for key in ("replaces", "equivalent_to")
    ) or len({c.evidence_id for c, _ in replaced}) != len(current):
        found.problem = "the active contracts disagree about the mapping for " + new
        return found
    earlier, later = Described(old), Described(new)
    for snapshot, side, name in ((pair[0], earlier, old), (pair[1], later, new)):
        for column in snapshot.values.get("columns", []):
            if same_name(column.get("name"), name):
                side.take(
                    {key: value for key, value in column.items() if key not in BUSINESS},
                    f"the table schema ({snapshot.evidence_id})",
                    snapshot.evidence_id,
                )
    for contract, item in replaced:
        later.take(item, label_of(contract), contract.evidence_id)
        if isinstance(item.get("previous"), dict):
            earlier.take(item["previous"], label_of(contract), contract.evidence_id)
    for contract, item in historical:
        earlier.take(item, label_of(contract), contract.evidence_id)
    continuity = (
        len({c.evidence_id for c, _ in historical}) == len(prior)
        and bool(prior)
        or (
            not prior
            and all(isinstance(item.get("previous"), dict) and item["previous"] for _, item in replaced)
        )
    ) and all(
        same_name(item.get("equivalent_to"), old) or same_name(item.get("replaces"), old)
        for _, item in replaced
    )
    kind, unit = compared("type", earlier, later), compared("unit", earlier, later)
    found.properties = [
        kind,
        unit,
        compared_scale(earlier, later, unit),
        compared("nullable", earlier, later),
    ]
    if any("currency" in side.said or "currency" in side.invalid for side in (earlier, later)):
        found.properties.append(compared("currency", earlier, later))
    contract_ids = tuple(dict.fromkeys(c.evidence_id for c in [*prior, *current]))
    declared = all(
        same_name(item.get("equivalent_to"), old) and contract.values.get("version")
        for contract, item in replaced
    )
    defined = compared("metric_definition", earlier, later).standing == "equal"
    for name in BUSINESS:
        dimension = compared(name, earlier, later)
        if not dimension.source_ids and name in WHEN_STATED:
            continue
        if not dimension.source_ids:
            if continuity and (declared or defined):
                basis = (
                    f"{label_of(replaced[0][0])} declares {new} equivalent to {old}"
                    if declared
                    else f"both fields have the same business metric definition: {later.written('metric_definition')}"
                )
                dimension = replace(
                    dimension,
                    standing="equal",
                    reason=f"{basis}, and no record states a different {dimension.label}",
                    source_ids=contract_ids,
                )
            elif continuity:
                dimension = replace(dimension, standing="unstated", source_ids=contract_ids)
            else:
                dimension = replace(dimension, source_ids=contract_ids)
        found.properties.append(dimension)
    kinds = (earlier.value("type"), later.value("type"))
    found.properties += [s for c, f in replaced if (s := sampled(c, f, old, new, kinds)) is not None]
    columns = [
        [
            (
                snapshot.evidence_id,
                {k: v for k, v in c.items() if k in {"description", "definition", "comment"}},
            )
            for c in snapshot.values.get("columns") or []
            if same_name(c.get("name"), name)
        ]
        for snapshot, name in ((pair[0], old), (pair[1], new))
    ]
    before_rows = [(c.evidence_id, f) for c, f in historical]
    before_rows += [
        (c.evidence_id, f["previous"]) for c, f in replaced if isinstance(f.get("previous"), dict)
    ]
    found.properties += described_apart(
        [*before_rows, *columns[0]], [*((c.evidence_id, f) for c, f in replaced), *columns[1]], old, new
    )
    others = {str(f["name"]) for c in [*prior, *current] for f in fields_of(c)}
    others |= {str(c.get("name")) for snapshot in pair for c in snapshot.values.get("columns") or []}
    others -= {old, new}
    found.properties += table_apart(prior, current, old, new, others)
    for contract in current:
        for key in ("currency", "unit"):
            said = str(contract.values.get(key) or "")
            if any(item.name in MONEY and clause_conflicts(item, said) for item in found.properties):
                reason = f"{label_of(contract)} gives the whole table the {key} {said}"
                found.properties.append(
                    Compared(f"table_{key}", "disagrees", reason=reason, source_ids=(contract.evidence_id,))
                )
    released = fc.other("producer_change_before_failure")
    linked = [e for i in released.evidence_ids if released.holds and (e := fc.book.items.get(i))]
    notes = [(c, "migration_note") for c in [*prior, *current]]
    notes += [(e, "summary") for e in linked if e.source_type == "deployment_event"]
    for record, key in notes:
        text = record.values.get(key)
        sentence = (
            "the source note has an ambiguous format"
            if text is not None and not isinstance(text, str)
            else statement_problem(text or "", old, new)
        )
        if sentence is None and key == "migration_note" and (remark := note_remark(text or "", old, new)):
            found.properties.append(
                Compared(
                    "remark",
                    "unstated",
                    reason=f"the source note adds “{remark}”",
                    source_ids=(record.evidence_id,),
                )
            )
        agreed = note_conflicts(found.properties, text, old, new, others) if isinstance(text, str) else []
        for clause in agreed:
            against = [item for item in found.properties if clause_conflicts(item, clause)]
            if against:
                said_of = next((i.new or i.old for i in against if i.new or i.old), "")
                reason = (
                    f"the note says “{clause}” ({record.evidence_id}), "
                    f"but the records document {against[0].label} as {said_of}"
                )
                found.properties = [
                    replace(
                        item,
                        standing="disagrees",
                        reason=reason,
                        source_ids=tuple(dict.fromkeys([*item.source_ids, record.evidence_id])),
                    )
                    if item in against
                    else item
                    for item in found.properties
                ]
                continue
            quoted = f"the note also says of both fields “{clause}” ({record.evidence_id})"
            found.properties = [
                replace(
                    item,
                    reason=f"{item.reason}; {quoted}",
                    source_ids=tuple(dict.fromkeys([*item.source_ids, record.evidence_id])),
                )
                if item.standing == "equal"
                and item.name in TOPICS
                and re.search(rf"(?i)\b(?:{TOPICS[item.name]})\b", clause)
                else item
                for item in found.properties
            ]
        if sentence is not None:
            conflict = "; ".join(read_sentence(sentence, {old, new}).unsettled) or sentence
            found.problem = f"the source note needs owner verification ({record.evidence_id}): “{sentence}”"
            found.ids = list(dict.fromkeys([*found.ids, record.evidence_id]))
            found.properties = [
                replace(
                    item,
                    standing="disagrees",
                    reason=found.problem,
                    source_ids=tuple(dict.fromkeys([*item.source_ids, record.evidence_id])),
                )
                if item.standing in {"equal", "unknown"}
                and item.name in TOPICS
                and re.search(rf"(?i)\b(?:{TOPICS[item.name]})\b", conflict)
                else item
                for item in found.properties
            ]
            held = {item.name for item in found.properties}
            found.properties += [
                Compared(name, "disagrees", reason=found.problem, source_ids=(record.evidence_id,))
                for name in sorted(WHEN_STATED & set(BUSINESS) - held)
                if re.search(rf"(?i)\b(?:{TOPICS[name]})\b", conflict)
            ]
            found.properties.append(
                Compared("source_note", "disagrees", reason=found.problem, source_ids=(record.evidence_id,))
            )
            break
    found.ids = list(dict.fromkeys([*found.ids, *(i for p in found.open for i in p.source_ids)]))
    return found

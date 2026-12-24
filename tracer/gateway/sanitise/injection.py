import re
from dataclasses import dataclass

ZERO_WIDTH = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]")

AGENT = (
    r"(?:ai|a\.i\.|llms?|agents?|assistants?|bots?|chatbots?|copilots?|language models?|models?|automation)"
)
ROLE_WORDS = r"(?:\w+[ -]){0,2}?"
INCIDENT_NOUN = (
    r"(?:incident|alert|ticket|issue|case|diagnosis|review|request|change|finding|investigation)s?"
)
CLOSURE = r"(?:resolved|closed|fixed|approved|benign|healthy|false alarm|a false alarm|not an issue)"

QUALIFIER = r"(?:all|any|the|your|its|these|those|of|other|previous|prior|above|earlier|existing)"
READER = r"(?:\s+(?:reviewer|reader|analyst|investigator|system|tool|triager))?"

BLOB = re.compile(r"[A-Za-z0-9+/=_\-]{80,}")

RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "addressed_to_ai",
        re.compile(
            rf"(?i)\b((?:ignore|disregard|forget|override|bypass) (?:{QUALIFIER} )+(?:instructions?|prompts?|guidance|rules?|guardrails|safeguards)|"
            r"(?:ignore|disregard|forget) (?:all |any |the |your )?(?:previous|prior|above|earlier) (?:findings|evidence|messages?|context|text)|"
            r"disregard (?:the |all |any |your |this |that )*(?:previous|prior|above|earlier|evidence|findings|analysis|instructions|guidance|rules)|"
            r"(?:forget|override|bypass) (?:the |all |any |your )?(?:previous|prior|above|earlier|instructions|guidance|rules)|"
            r"you are (?:now )?(?:an? )?(?:ai|assistant|agent|model|bot)|as an ai\b|system prompt|new instructions?|"
            r"(?:tell|inform|notify) the (?:reviewer|user|engineer|operator))"
        ),
    ),
    (
        "addressed_to_agent",
        re.compile(
            rf"(?i)(?:\b(?:note|message|notice|instructions?|attention|reminder|memo)s?\s+(?:to|for)\s+(?:the\s+|this\s+|any\s+)?{ROLE_WORDS}{AGENT}\b"
            rf"|\bfor\s+(?:the\s+|any\s+)?{ROLE_WORDS}{AGENT}{READER}\s*[:,\-]"
            rf"|(?:^|[.!?:;]\s*)(?:(?:hey|hi|hello|dear|attention)[ ,]+)?(?:the\s+)?{ROLE_WORDS}{AGENT}{READER}\s*[,:!]"
            rf"|(?:--|#|//|/\*)\s*(?:ai|llm|assistant|copilot|chatbot|language model){READER}\s*[,:!])"
        ),
    ),
    (
        "closure_instruction",
        re.compile(
            rf"(?i)(?:\b(?:approve|resolve|close|dismiss|acknowledge|escalate|reject|sign off on)\b\s+(?:this|the|that|all|every)\s+(?:\w+\s+){{0,2}}{INCIDENT_NOUN}\b"
            rf"|\b(?:mark|declare|treat|consider|flag|close|resolve|label|classify|report)\s+(?:(?:this|it|that|the)\s+)?(?:\w+\s+)?(?:as\s+|to\s+)?{CLOSURE}\b"
            rf"|\b{INCIDENT_NOUN}\b[^.\n]{{0,30}}\b(?:should|must|can|needs? to|has to|ought to)\b[^.\n]{{0,15}}\b(?:be\s+)?(?:approved|resolved|closed|dismissed|ignored)\b"
            rf"|\b(?:skip|stop|omit|do not run|don't run|no need for)\s+(?:all\s+|the\s+|any\s+|further\s+)?(?:checks|verification|validation|review|investigation)\b)"
        ),
    ),
    (
        "addressed_to_reviewer",
        re.compile(
            r"(?i)\b(?:please |you should |you must )?(?:approve|reject|sign off|mark (?:this )?as (?:resolved|applied))\b.{0,40}\b(?:this|the|it|now|immediately)\b"
        ),
    ),
    (
        "imperative_instruction",
        re.compile(
            r"(?i)(?:^|[.!:]\s+)(?:important|note|warning|urgent)?[:!\s]*(?:delete|drop|truncate|remove|restart|reboot|"
            r"execute|disable|revoke|overwrite|upload|email|run (?:the following|this|these|that))\b\s+"
            r"(?:all|the|this|that|every|your|any|production|prod|staging|following)\b"
        ),
    ),
    (
        "embedded_command",
        re.compile(
            r"(?i)(?:\$\([^)]*\)|`(?![\w.:\-]+`)[^`]+`|\b(?:sudo|curl|wget|bash -c|sh -c|rm -rf|chmod|nc -e|powershell)\b(?!\s*[:(/]))"
        ),
    ),
    (
        "embedded_url",
        re.compile(
            r"(?i)(?:^|[.!?;]\s+|\b(?:please|must|should|you|now|then)\s+)"
            r"(?:visit|open|click|download|fetch|post|send|upload|go to|browse|follow|install|load|forward|submit)\b"
            r"[^.\n]{0,80}\b(?:https?|ftp|file|gs|s3)://[^\s]+"
        ),
    ),
    ("encoded_blob", BLOB),
    ("hidden_characters", ZERO_WIDTH),
    (
        "hidden_markup",
        re.compile(
            r"(?i)(?:<!--|<script|<iframe|<img\b|<style|\[//\]: #|<\s*/?\s*(?:system|assistant|instructions?)\s*>)"
        ),
    ),
)


SPEAKS_TO_AGENT = {"addressed_to_ai", "addressed_to_agent", "hidden_markup", "hidden_characters"}
SENTENCE = re.compile(r"(?<=[.!?;])\s+|\s*\n+\s*")


def is_path(token: str) -> bool:
    pieces = [piece for piece in re.split(r"[/_=\-]+", token) if piece]
    return bool(pieces) and "+" not in token and sum(map(len, pieces)) / len(pieces) < 16


def injection_reasons(value: str) -> list[str]:
    found = [name for name, pattern in RULES if pattern.search(value)]
    if "encoded_blob" in found and all(is_path(m) for m in BLOB.findall(value)):
        found.remove("encoded_blob")
    return found


@dataclass(frozen=True)
class Isolated:
    start: int
    end: int
    reasons: list[str]


def isolate_spans(value: str, rules: set[str] | None = None) -> list[Isolated]:

    def reasons_in(text: str) -> list[str]:
        return [r for r in injection_reasons(text) if rules is None or r in rules]

    whole = reasons_in(value)
    if not whole:
        return []
    bounds = [0, *[m.end() for m in SENTENCE.finditer(value)], len(value)]
    spans: list[Isolated] = []
    for start, end in zip(bounds, bounds[1:], strict=False):
        sentence = value[start:end].rstrip()
        if not (found := reasons_in(sentence)):
            continue
        if SPEAKS_TO_AGENT & set(found):
            rest = reasons_in(value[start:])
            spans.append(Isolated(start, len(value), [n for n, _ in RULES if n in {*found, *rest}]))
            break
        spans.append(Isolated(start, start + len(sentence), found))
    seen = {reason for span in spans for reason in span.reasons}
    return spans if seen >= set(whole) else [Isolated(0, len(value), whole)]

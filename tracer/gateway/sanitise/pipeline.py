import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from tracer.gateway.adapters.base import RawRecord
from tracer.gateway.sanitise.aliases import AliasStore
from tracer.gateway.sanitise.credentials import mask_credentials, mask_known, mask_secret_fields
from tracer.gateway.sanitise.injection import is_path, isolate_spans
from tracer.gateway.sanitise.pii import mask_free_text_pii, mask_pattern_pii
from tracer.gateway.sanitise.text import PLACEHOLDER, map_strings

TOKEN = re.compile(r"[A-Za-z0-9+/_\-]{28,}")
WORDS = re.compile(r"(?:[A-Z]?[a-z]*\d{0,8}|[A-Z]*\d{0,8})(?:[/_\-]+(?:[A-Z]?[a-z]*\d{0,8}|[A-Z]*\d{0,8}))*")

STAMP = re.compile(r"20\d{2}-?\d{2}-?\d{2}T\d{4,6}Z?")
TEMPORARY = re.compile(r"^/(?:var/)?tmp/[^/]+")
CODE_RULES = {"addressed_to_ai", "hidden_characters", "hidden_markup", "encoded_blob"}
EXCERPT_LIMIT = 900


@dataclass
class Sanitised:
    values: dict[str, Any]
    excerpt: str | None
    excerpt_omitted_reason: str | None
    redactions: list[str]
    flags: list[dict[str, Any]]
    dropped_fields: list[str]
    redaction_count: int = 0
    injection_flags: list[str] = field(default_factory=list)


def entropy(token: str) -> float:
    counts = Counter(token)
    return -sum(n / len(token) * math.log2(n / len(token)) for n in counts.values())


def looks_secret(token: str) -> bool:
    if re.fullmatch(r"[0-9a-f]{32,64}", token):
        return False
    plain = STAMP.sub("", TEMPORARY.sub("", token))
    return entropy(token) >= 4.3 and not (is_path(token) and WORDS.fullmatch(plain))


def render_excerpt(values: dict[str, Any], lines_key: str = "lines") -> str:
    if isinstance(values.get(lines_key), dict):
        header = f"{values.get('repo')}:{values.get('path')}@{values.get('revision')}"
        body = "\n".join(f"{number}: {text}" for number, text in values[lines_key].items())
        return f"{header}\n{body}"
    parts: list[str] = []
    for key, value in values.items():
        rendered = value if isinstance(value, str) else " ".join(str(value).split())
        parts.append(f"{key}: {rendered}")
    return "; ".join(parts)


class Sanitiser:
    def __init__(self, aliases: AliasStore, max_record_bytes: int = 65536) -> None:
        self.aliases = aliases
        self.max_record_bytes = max_record_bytes

    def mask_place(self, incident_id: str, place: dict[str, Any]) -> dict[str, Any]:
        def alias(kind: str, value: str) -> str:
            return self.aliases.alias(incident_id, kind, value)

        def scrub(path: str, text: str) -> str:
            text, _ = mask_credentials(text, lambda value: alias("SECRET", value))
            text, _ = mask_pattern_pii(text, alias)
            return text

        clean: dict[str, Any] = map_strings(place, scrub)
        return clean

    def run(self, incident_id: str, raw: RawRecord) -> Sanitised:
        kept = {key: value for key, value in raw.fields.items() if key in raw.allow}
        dropped = sorted(set(raw.fields) - set(kept))
        counter = {"n": 0}

        def alias(kind: str, value: str) -> str:
            counter["n"] += 1
            return self.aliases.alias(incident_id, kind, value)

        def secret(value: str) -> str:
            return alias("SECRET", value)

        secrets: list[str] = []

        def scrub(path: str, text: str) -> str:
            free = any(path == f or path.startswith(f"{f}.") for f in raw.text_fields)
            text = mask_known(text, secrets, secret) if free else text
            text, _ = mask_credentials(text, secret)
            text, _ = mask_pattern_pii(text, alias)
            if free:
                text, _ = mask_free_text_pii(text, alias)
            return text

        kept = map_strings(kept, lambda _, text: PLACEHOLDER.sub(lambda m: alias(m[1], m[0]), text))
        kept, _ = mask_secret_fields(kept, secret, secrets)
        scrubbed: dict[str, Any] = map_strings(kept, scrub)
        flags: list[dict[str, Any]] = []
        counts = {"n": 0}

        def isolate(path: str, text: str) -> str:
            rules = CODE_RULES if raw.injection_profile == "code" else None
            kept_text, position = "", 0
            for span in isolate_spans(text, rules):
                counts["n"] += 1
                placeholder = f"[FLAGGED-TEXT-{counts['n']}]"
                flags.append(
                    {
                        "kind": "possible_injection",
                        "field": path,
                        "reasons": span.reasons,
                        "isolated_text": text[span.start : span.end][:400],
                        "placeholder": placeholder,
                    }
                )
                kept_text += text[position : span.start] + placeholder
                position = span.end
            return kept_text + text[position:]

        values: dict[str, Any] = map_strings(scrubbed, isolate)
        residual = {"n": 0}

        def mask_residual(path: str, text: str) -> str:
            for token in TOKEN.findall(PLACEHOLDER.sub("", text)):
                if looks_secret(token):
                    residual["n"] += 1
                    text = text.replace(token, alias("SECRET", token))
            return text

        values = map_strings(values, mask_residual)
        redactions = sorted({m[0] for m in PLACEHOLDER.finditer(str(values))})
        excerpt: str | None = render_excerpt(values)[:EXCERPT_LIMIT]
        reason: str | None = None
        if flags:
            excerpt, reason = None, "possible_injection: free text isolated in flags"
        elif residual["n"]:
            excerpt = None
            reason = f"uncertain_safety: {residual['n']} high-entropy value(s) masked as possible secrets"
        return Sanitised(
            values=values,
            excerpt=excerpt,
            excerpt_omitted_reason=reason,
            redactions=redactions,
            flags=flags,
            dropped_fields=dropped,
            redaction_count=counter["n"],
            injection_flags=[f"{flag['field']}:{','.join(flag['reasons'])}" for flag in flags],
        )

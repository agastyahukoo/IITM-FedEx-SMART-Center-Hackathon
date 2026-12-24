import json
import re
from collections.abc import Callable
from threading import Lock
from typing import Any

from detect_secrets.core.scan import scan_line
from detect_secrets.settings import configure_settings_from_baseline

from tracer.gateway.sanitise.text import PLACEHOLDER

STRUCTURAL_KEYS = "primary|foreign|partition|sort|join|dedup|cache|shard|group|natural|surrogate|idempotency|clustering|row|composite|lookup"
SECRET_WORDS = "pass|password|passwd|passphrase|passcode|pwd|secret|token|key"
MASKED = r"\[SECRET-\d+\](?![^\s\"',;]*\w)"
NOT_A_VALUE = rf"(?!(?:null|none|true|false|nil|undefined|\*+)\b|{MASKED})"
VALUE = rf"[\"']?{NOT_A_VALUE}([^\s\"',;]{{3,}})"

ENV_STYLE = re.compile(
    rf"(?<![A-Za-z0-9_])(?:[A-Z0-9]+_)*(?:{SECRET_WORDS.upper()})(?:_[A-Z0-9]+)*[\"']?\s*[=:]\s*{VALUE}"
)
LOWER_STYLE = re.compile(
    rf"(?<![A-Za-z0-9_])(?!(?:{STRUCTURAL_KEYS})[_.\-]key\b)(?:[a-z0-9]+[_.\-])*(?:{SECRET_WORDS})(?:[_.\-][a-z0-9]+)*[\"']?\s*[=:]\s*{VALUE}"
)
STRUCTURAL_KEY = re.compile(rf"(?:^|(?<=_))(?:{STRUCTURAL_KEYS})_key(?=_|$)")
SECRET_NAME = re.compile(rf"(?:^|_)(?:{SECRET_WORDS}|passwords|secrets|credentials?)(?:_|$)")

MEASURE = re.compile(
    r"_(?:ttl|age|days?|hours?|minutes?|seconds?|secs?|ms|length|len|size|counts?|limits?|max|min|rate|ratio|share"
    r"|percent|threshold|timeout|expiry|expires?(?:_in)?|expiration|interval|attempts|retries|enabled|required"
    r"|version|budget|quota|window|bytes|chars|per_[a-z]+)$"
)
QUANTITY = re.compile(r"(?i)(?:true|false|-?\d{1,9}(?:\.\d+)?\s?(?:ms|s|sec|m|min|h|d|days?|%|[kmgt]i?b?)?)")
NAME_FIELDS = {
    "setting",
    "key",
    "name",
    "parameter",
    "variable",
    "field",
    "secret_name",
    "property",
    "option",
}
VALUE_FIELD = re.compile(
    r"^(?:(?:[a-z0-9]+_)*(?:values?|val)|old|new|previous|prior|current|before|after|from|to|default|content|data)$"
)
SESSION_NAMES = (
    r"session[_.\-]?(?:id|key|token)|j?sessionid|phpsessid|asp\.net_sessionid|sid|connect\.sid"
    r"|(?:x[_\-])?(?:csrf|xsrf)[_\-]?token|remember[_\-]?token|refresh[_\-]?token|access[_\-]?token"
)
SESSION_STYLE = re.compile(rf"(?i)(?<![A-Za-z0-9_.\-])(?:{SESSION_NAMES})[\"']?\s*[=:]\s*{VALUE}")
COOKIE_HEADER = re.compile(r"(?i)\b(?:set-)?cookie[\"']?\s*[:=]\s*[\"']?([^\r\n\"']+)")
COOKIE_PAIR = re.compile(r"([^\s=;,]+)=([^;,\s\"']+)")
COOKIE_ATTRIBUTES = {"path", "domain", "expires", "max-age", "samesite", "priority", "version", "comment"}
SENSITIVE_KEY = re.compile(
    rf"(?i)^(?:(?:proxy-)?authori[sz]ation|(?:set-)?cookies?|{SESSION_NAMES}|x-api-key|api[_\-]?key|apikey"
    r"|(?:[a-z0-9]+[_.\-])*(?:passwords?|passwd|passphrase|passcode|pwd|secrets?|credentials?|api[_\-]?key"
    r"|private[_\-]?key|secret[_\-]?key|access[_\-]?key|token)(?:[_.\-](?:old|new|previous|current|value|\d+))?)$"
)
ISSUED = re.compile(r"\[SECRET-\d+(?:\]|$)")
PRIVATE_KEY_ID = re.compile(r"(?i)private_?key_?id[\"']?\s*[=:]\s*[\"']?([0-9a-f]{16,})")

PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "SECRET",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    ),
    ("SECRET", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("SECRET", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("SECRET", re.compile(r"\bya29\.[0-9A-Za-z_\-]{10,}")),
    ("SECRET", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    ("SECRET", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("SECRET", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("SECRET", re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/=\-]{12,}")),
    (
        "SECRET",
        re.compile(
            r"(?i)\b(?:proxy-)?authori[sz]ation[\"']?\s*[:=]\s*[\"']?"
            r"(?:(?:basic|bearer|digest|token|negotiate|ntlm|hmac|apikey|key|sharedaccesssignature)\s+)?"
            r"(?!(?:failed|denied|error|required|header|missing|for|of|is|was)\b)([^\s\"',;]{3,})"
        ),
    ),
    ("SECRET", SESSION_STYLE),
    ("SECRET", re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s:@/]+:([^\s@/]+)@[^\s]+")),
    (
        "SECRET",
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|secret|token|api[_\-]?key|apikey|access[_\-]?key|client[_\-]?secret)"
            r"\b\s*[=:]\s*[\"']?([^\s\"',;]{4,})"
        ),
    ),
    ("SECRET", ENV_STYLE),
    ("SECRET", LOWER_STYLE),
    ("SECRET", PRIVATE_KEY_ID),
)

SETTINGS = {
    "plugins_used": [
        {"name": "AWSKeyDetector"},
        {"name": "AzureStorageKeyDetector"},
        {"name": "BasicAuthDetector"},
        {"name": "GitHubTokenDetector"},
        {"name": "JwtTokenDetector"},
        {"name": "PrivateKeyDetector"},
        {"name": "SlackDetector"},
        {"name": "StripeDetector"},
        {"name": "TwilioKeyDetector"},
        {"name": "KeywordDetector"},
    ]
}


_SCAN_LOCK = Lock()
_configured = False


def detected_secret_values(line: str) -> list[str]:
    global _configured
    with _SCAN_LOCK:
        if not _configured:
            configure_settings_from_baseline(SETTINGS)
            _configured = True
        return [secret.secret_value for secret in scan_line(line) if secret.secret_value]


def plain_name(name: str) -> str:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name)
    return re.sub(r"[^A-Za-z0-9]+", "_", spaced).strip("_").lower()


def names_a_secret(name: str) -> bool:
    return bool(SECRET_NAME.search(STRUCTURAL_KEY.sub("", plain_name(name))))


def is_sensitive_key(name: str) -> bool:
    return bool(SENSITIVE_KEY.match(name) or SENSITIVE_KEY.match(plain_name(name)))


def is_quantity(name: str, value: Any) -> bool:
    if not MEASURE.search(plain_name(name)):
        return False
    return isinstance(value, int | float) or (
        isinstance(value, str) and QUANTITY.fullmatch(value.strip()) is not None
    )


def secret_fields(record: dict[str, Any]) -> list[str]:
    named = [v for k, v in record.items() if plain_name(str(k)) in NAME_FIELDS and isinstance(v, str)]
    setting = next((n for n in named if names_a_secret(n)), None)
    found = []
    for key, value in record.items():
        paired = setting is not None and VALUE_FIELD.match(plain_name(str(key))) is not None
        if value is None or value in ("", [], {}) or not (paired or is_sensitive_key(str(key))):
            continue
        if not is_quantity(str(setting) if paired else str(key), value):
            found.append(key)
    return found


def leaves(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in leaves(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in leaves(item)]
    return [] if value is None or isinstance(value, bool) else [str(value)]


def mask_credentials(value: str, alias: Callable[[str], str]) -> tuple[str, int]:
    count = 0
    quantities: set[str] = set()

    def replace_span(text: str, start: int, end: int) -> str:
        nonlocal count
        count += 1
        return text[:start] + alias(text[start:end]) + text[end:]

    for header in list(COOKIE_HEADER.finditer(value))[::-1]:
        start, end = header.span(1)
        segment = header.group(1)
        for pair in list(COOKIE_PAIR.finditer(segment))[::-1]:
            name, secret = pair.group(1), pair.group(2)
            if name.lower() in COOKIE_ATTRIBUTES or PLACEHOLDER.match(secret):
                continue
            count += 1
            segment = segment[: pair.start(2)] + alias(secret) + segment[pair.end(2) :]
        value = value[:start] + segment + value[end:]
    for _, pattern in PATTERNS:
        position = 0
        while (match := pattern.search(value, position)) is not None:
            group = 1 if pattern.groups else 0
            start, end = match.span(group)
            name = re.split(r"[\"']?\s*[=:]", match.group(0), maxsplit=1)[0]
            ordinary = pattern in (ENV_STYLE, LOWER_STYLE) and not names_a_secret(name)
            masked = PLACEHOLDER.fullmatch(value[start:end]) or re.match(MASKED, value[start:])
            if ordinary or masked or is_quantity(name, value[start:end]):
                quantities.add(value[start:end])
                position = end
                continue
            value = replace_span(value, start, end)
            position = start + 1
    for secret in detected_secret_values(value):
        if len(secret) >= 6 and secret in value and secret not in quantities and not ISSUED.match(secret):
            value = value.replace(secret, alias(secret))
            count += 1
    return value, count


def mask_secret_fields(
    value: Any, alias: Callable[[str], str], secrets: list[str] | None = None
) -> tuple[Any, int]:
    if isinstance(value, list):
        masked = [mask_secret_fields(item, alias, secrets) for item in value]
        return [m for m, _ in masked], sum(n for _, n in masked)
    if not isinstance(value, dict):
        return value, 0
    hidden, count, result = set(secret_fields(value)), 0, {}
    for key, item in value.items():
        if key not in hidden:
            result[key], found = mask_secret_fields(item, alias, secrets)
            count += found
        elif isinstance(item, str) and PLACEHOLDER.fullmatch(item):
            result[key] = item
        else:
            if secrets is not None:
                secrets.extend(leaves(item))
            text = item if isinstance(item, str) else json.dumps(item, sort_keys=True, default=str)
            result[key], count = alias(text), count + 1
    return result, count


def mask_known(text: str, secrets: list[str], alias: Callable[[str], str]) -> str:
    for secret in sorted({s for s in secrets if len(s) >= 4}, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(secret)}(?!\w)", lambda m: alias(m[0]), text)
    return text

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TEMPLATES = ("planner", "diagnostician", "adviser", "narrator", "lead", "answer", "repair")
SECOND = "\n\n--- second decision ---\n"
VERSION = re.compile(r"^version: (\S+)\n", re.MULTILINE)


@dataclass(frozen=True)
class Prompt:
    template_id: str
    system: str
    body: str
    sha256: str
    version: str

    def render(self, **fields: str) -> str:
        text = self.body
        for key, value in fields.items():
            text = text.replace("{{" + key + "}}", value)
        return text


class PromptLibrary:
    def __init__(self, directory: Path) -> None:
        preamble = (directory / "_preamble.md").read_text()
        self.prompts: dict[str, Prompt] = {}
        self.second: dict[str, Prompt] = {}
        for template_id in TEMPLATES:
            text = (directory / f"{template_id}.md").read_text()
            found = VERSION.match(text)
            body = text[found.end() :] if found else text
            digest = hashlib.sha256((preamble + text).encode()).hexdigest()
            version = found.group(1) if found else "unversioned"
            body, _, second = body.partition(SECOND)
            self.prompts[template_id] = Prompt(template_id, preamble.strip(), body, digest, version)
            if second:
                name = f"{template_id}_second"
                self.second[name] = Prompt(name, preamble.strip(), second, digest, version)

    def get(self, template_id: str) -> Prompt:
        return self.prompts.get(template_id) or self.second[template_id]

    def hashes(self) -> dict[str, str]:
        return {k: v.sha256 for k, v in sorted(self.prompts.items())}

    def versions(self) -> dict[str, str]:
        return {k: v.version for k, v in sorted(self.prompts.items())}


SYSTEM_ID = re.compile(r"[ECDH]\d+")
TAGS = re.compile(r"(?i)<\s*/?\s*untrusted\s*>")


class Trusted(str):
    pass


def trusted(value: str) -> Trusted:
    return Trusted(value)


def untrusted(text: str) -> str:
    return f"<untrusted>{TAGS.sub('', text)}</untrusted>"


def unsealed(text: str) -> str:
    return TAGS.sub("", re.sub(r"(?i)\\u003c(/?untrusted)\\u003e", r"<\1>", text))


def lean(value: Any) -> Any:
    if isinstance(value, dict):
        kept = {k: lean(v) for k, v in value.items()}
        return {k: v for k, v in kept.items() if v is not None and v != "" and v != [] and v != {}}
    if isinstance(value, list | tuple):
        return [lean(v) for v in value]
    return value


def seal(value: Any) -> Any:
    if isinstance(value, Trusted):
        return str(value)
    if isinstance(value, str):
        return value if SYSTEM_ID.fullmatch(value) else untrusted(value)
    if isinstance(value, dict):
        return {k: seal(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [seal(v) for v in value]
    return value

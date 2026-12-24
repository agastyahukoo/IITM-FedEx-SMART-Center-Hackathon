import codecs
import json
from pathlib import Path

import yaml

MARKED = {codecs.BOM_UTF8: "utf-8-sig", codecs.BOM_UTF16_LE: "utf-16", codecs.BOM_UTF16_BE: "utf-16"}
NEUTRAL = {
    "",
    ".txt",
    ".log",
    ".out",
    ".json",
    ".jsonl",
    ".ndjson",
    ".csv",
    ".yaml",
    ".yml",
    ".export",
    ".dump",
}


def decoded(raw: bytes) -> str:
    encoding = next((name for mark, name in MARKED.items() if raw.startswith(mark)), "utf-8")
    return raw.decode(encoding)


def is_json(text: str) -> bool:
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def opened(path: Path, text: str) -> tuple[Path, str, str | None]:
    suffix, start = path.suffix.lower(), text.lstrip()[:1]
    if suffix not in NEUTRAL or start not in {"{", "["}:
        return path, text, None
    if suffix in {".yaml", ".yml"} and not is_json(text):
        return path, text, None
    if is_json(text) and not (suffix in {".jsonl", ".ndjson"} and "\n" not in text.strip()):
        note = None if suffix == ".json" else "its content is JSON, so it was read as JSON"
        return path.with_suffix(".json"), text, note
    lines = [line for line in text.splitlines() if line.strip()]
    good = [line for line in lines if is_json(line)]
    if start == "{" and good and len(good) * 2 >= len(lines):
        lost = len(lines) - len(good)
        if lost:
            return (
                path.with_suffix(".jsonl"),
                "\n".join(good),
                f"{lost} of {len(lines)} lines are not JSON, skipped",
            )
        same = suffix in {".jsonl", ".ndjson"}
        return (
            (path if same else path.with_suffix(".jsonl")),
            text,
            None if same else "read as one JSON record per line",
        )
    if suffix == ".json":
        try:
            data = yaml.safe_load(text)
            return path, json.dumps(data, default=str), "not valid JSON, read leniently"
        except (yaml.YAMLError, ValueError, TypeError, RecursionError):
            return path, text, None
    return path, text, None

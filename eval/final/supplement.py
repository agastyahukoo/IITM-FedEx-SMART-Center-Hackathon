import json
from functools import cache
from pathlib import Path
from typing import Any

SUPPLEMENT = Path(__file__).with_name("supplement.json")


@cache
def supplement() -> dict[str, Any]:
    found: dict[str, Any] = json.loads(SUPPLEMENT.read_text())
    return found


def labelled(key: dict[str, Any]) -> dict[str, Any]:
    added, case = supplement(), str(key.get("case"))
    extra = {"severity": added["severity"].get(case), "access_edit": added["access_edits"].get(case)}
    return {name: value for name, value in extra.items() if value is not None} | key

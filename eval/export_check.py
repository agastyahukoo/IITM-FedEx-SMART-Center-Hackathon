import json
import re
from html import unescape
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from eval.inprocess import ROOT

FILES = ("package.json", "report.html", "trace.ndjson", "usage.json")


def validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads((ROOT / "schemas" / name).read_text()))


def shown(value: Any) -> list[str]:
    if value in (None, "", [], {}):
        return []
    if isinstance(value, dict):
        return [str(v) for v in value.values() if v not in (None, "")]
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def disagreements(package: dict[str, Any], html: str) -> list[str]:
    identity, observation = package.get("identity", {}), package.get("observation", {})
    diagnosis, rec = package.get("diagnosis", {}), package.get("recommendation", {})
    review, links = package.get("review", {}), diagnosis.get("causal_links") or []
    change = rec.get("proposed_change") or {}
    expected = {
        "verdict": observation.get("verdict"),
        "first failing component": (observation.get("locations") or {}).get("first_failing_component"),
        "cause grade": diagnosis.get("cause_grade"),
        "root cause": diagnosis.get("root_cause_statement"),
        "missing checks": diagnosis.get("missing_checks"),
        "severity": (observation.get("severity") or {}).get("level"),
        "severity reasons": [f["finding"] for f in (observation.get("severity") or {}).get("factors", [])],
        "summary": [line["text"] for line in diagnosis.get("narrative") or []],
        "causal link": [link["statement"] for link in links],
        "chronology": [e["label"] for e in (package.get("investigation") or {}).get("timeline") or []],
        "recommendation status": (rec.get("status") or "").replace("_", " ").capitalize(),
        "recommendation": rec.get("description"),
        "target": rec.get("target") if rec.get("target") != "unknown" else None,
        "withheld reason": rec.get("withheld_reason"),
        "proposed diff": (change.get("diff") or "").splitlines(),
        "affected component": [c["name"] for c in rec.get("affected_components") or []],
        **{
            name.replace("_", " "): rec.get(name)
            for name in ("prerequisites", "risks", "validation", "stop_conditions", "assumptions", "rollback")
        },
        "review state": review.get("decision_state"),
        "degraded reasons": identity.get("degraded_reasons") if identity.get("degraded") else None,
        "follow-up question": identity.get("follow_up_question"),
    }

    page = APPENDIX.sub("", html)
    text = unescape(page)
    linked = set(LINK.findall(page))
    unlinked = sorted({i for link in links for i in link["supporting_ids"]} - linked)
    return [
        f"report.html: {i} supports a causal link in package.json and is not linked" for i in unlinked
    ] + [
        f"report.html: {name} differs from package.json ({item[:60]!r} not shown)"
        for name, value in expected.items()
        for item in shown(value)
        if item not in text
    ]


def schema_problems(name: str, document: Any, where: str) -> list[str]:
    return [f"{where}: {error.json_path}: {error.message}" for error in validator(name).iter_errors(document)]


ANCHOR = re.compile(r'\bid="([^"]+)"')
LINK = re.compile(r'href="#([^"]+)"')
APPENDIX = re.compile(r"<details><summary>Full approval package · JSON</summary>.*?</details>", re.S)


def check_export(folder: Path) -> list[str]:
    missing = [name for name in FILES if not (folder / name).is_file()]
    if missing:
        return [f"{folder.name}: missing {', '.join(missing)}"]
    try:
        package = json.loads((folder / "package.json").read_text())
        usage = json.loads((folder / "usage.json").read_text())
        events = [
            json.loads(line) for line in (folder / "trace.ndjson").read_text().splitlines() if line.strip()
        ]
    except json.JSONDecodeError as error:
        return [f"{folder.name}: not valid JSON: {error}"]
    problems = schema_problems("approval_package.schema.json", package, "package.json")
    problems += schema_problems("usage.schema.json", usage, "usage.json")
    for index, event in enumerate(events, 1):
        problems += schema_problems("trace_event.schema.json", event, f"trace.ndjson line {index}")
    if not events:
        problems.append("trace.ndjson: no events")
    identity = package.get("identity", {})
    html = (folder / "report.html").read_text()
    if identity.get("incident_id", "") not in html:
        problems.append("report.html: does not name the incident")
    targets = set(ANCHOR.findall(html))
    broken = sorted(set(LINK.findall(html)) - targets)
    if broken:
        problems.append(f"report.html: links with no target {', '.join(broken[:8])}")
    problems += disagreements(package, html)
    if package.get("recommendation", {}).get("status") == "applied":
        problems.append("package.json: a recommendation is marked applied")
    return problems

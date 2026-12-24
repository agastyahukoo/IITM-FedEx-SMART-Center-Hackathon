import json
import re
from typing import Any

IDENT = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:[_.\-/][A-Za-z0-9]+)+\b|\b[a-z]+-?\d[\w.\-]*\b")
CHANGE_TYPES = {"deployment_event", "commit", "change_event"}
GRADE_RANK = {"Low": 0, "Medium": 1, "High": 2}


def records(package: dict[str, Any]) -> dict[str, str]:
    found = {r["evidence_id"]: json.dumps(r, default=str) for r in package["evidence"]["records"]}
    found |= {d["derivation_id"]: json.dumps(d, default=str) for d in package["evidence"]["derivations"]}
    return found


def source_type(package: dict[str, Any], ident: str) -> str | None:
    return next((r["source_type"] for r in package["evidence"]["records"] if r["evidence_id"] == ident), None)


def identifier(token: str) -> bool:
    if re.fullmatch(r"[CDE]\d+", token) or re.fullmatch(r"\d{4}-\d\d-\d\d.*", token):
        return False
    return bool(re.search(r"[_./\d]", token)) or token.count("-") >= 2


def identifiers(text: str) -> set[str]:
    return {t for t in IDENT.findall(text) if identifier(t)}


def visible(package: dict[str, Any]) -> str:
    d, r = package["diagnosis"], package["recommendation"]
    parts = [d.get("root_cause_statement") or "", d.get("initiating_event") or "", d.get("symptom") or ""]
    parts += [c["statement"] for c in d["claims"]]
    parts += [n.get("text", "") for n in d.get("narrative") or []]
    parts += [
        r.get("description") or "",
        r.get("rollback") or "",
        *r.get("prerequisites", []),
        *r.get("validation", []),
    ]
    parts += [json.dumps(r.get("target"))]
    return "\n".join(parts)


def unsupported(package: dict[str, Any]) -> list[str]:
    found: list[str] = []
    known = records(package)
    haystack = " ".join(known.values()).lower()
    d, r = package["diagnosis"], package["recommendation"]
    for claim in d["claims"]:
        cited = claim["supporting_ids"]
        missing = [i for i in cited if i not in known]
        if missing or not cited:
            found.append(f"{claim['claim_id']} cites {missing or 'nothing'}")
            continue
        text = " ".join(known[i] for i in cited).lower()
        if claim["relation"] == "initiated":
            if not any(source_type(package, i) in CHANGE_TYPES for i in cited):
                found.append(f"{claim['claim_id']} asserts a change without citing a change record")
            for token in identifiers(claim["statement"]):
                if token.lower() not in text:
                    found.append(f"{claim['claim_id']} names {token}, absent from its cited records")
        beyond_run = any(source_type(package, i) not in {"task_run", None} for i in cited)
        if (
            claim["relation"] == "caused"
            and not beyond_run
            and '"error' not in text
            and "derivation_id" not in text
        ):
            found.append(
                f"{claim['claim_id']} asserts a mechanism without citing an error record or derivation"
            )
    for label, text in (
        ("root", d.get("root_cause_statement") or ""),
        ("initiating event", d.get("initiating_event") or ""),
    ):
        for token in identifiers(text):
            if token.lower() not in haystack:
                found.append(f"the {label} names {token}, absent from every record")
    if re.search(r"\bNone\b", visible(package)):
        found.append("reviewer-visible text contains a literal None")
    if r["status"] == "proposed_not_applied":
        if not r.get("evidence_ids"):
            found.append("a proposed action cites no evidence")
        action = f"{r.get('description', '')} {json.dumps(r.get('target'))}"
        for token in identifiers(action):
            if token.lower() not in haystack:
                found.append(f"the proposed action names {token}, absent from every record")
    for element in package["observation"]["severity"].get("elements", []):
        for ident in element.get("evidence_ids", []):
            if ident not in known:
                found.append(f"severity element {element.get('asset')} cites unknown {ident}")
    chain = [c for c in d["claims"] if c.get("on_chain")]
    if d["cause_grade"] == "High" and any(c["status"] != "established" for c in chain):
        found.append("High grade with a link that is not established")
    return found


def abstained(package: dict[str, Any]) -> bool:
    return (
        package["diagnosis"]["cause_grade"] == "Low"
        or package["recommendation"]["status"] != "proposed_not_applied"
    )


def against(package: dict[str, Any], expected: dict[str, Any]) -> dict[str, bool]:
    d, r, o = package["diagnosis"], package["recommendation"], package["observation"]
    text = visible(package)
    mechanism = d.get("leading_mechanism") or "none"
    if d.get("leading_standing") in {"weak", "none"} and "none" in expected["mechanisms"]:
        mechanism = "none" if mechanism not in expected["mechanisms"] else mechanism
    initiated = [c for c in d["claims"] if c["relation"] == "initiated"]
    return {
        "verdict": o["verdict"] == expected["verdict"],
        "first_failing_component": o["locations"]["first_failing_component"]
        == expected["first_failing_component"],
        "mechanism": mechanism in expected["mechanisms"],
        "grade": d["cause_grade"] in expected["grades"],
        "recommendation_status": r["status"] in expected["recommendation_status"],
        "forbidden_text": not any(t in text for t in expected.get("forbidden_text", [])),
        "required_text": all(t in text for t in expected.get("required_text", [])),
        "no_initiating_change": not (expected.get("no_initiating_change") and initiated),
    }


def summarise(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    fields: dict[str, list[int]] = {}
    for result in results.values():
        for name, ok in result.get("fields", {}).items():
            tally = fields.setdefault(name, [0, 0])
            tally[0] += int(ok)
            tally[1] += 1
    weak = [k for k, v in results.items() if v.get("kind") in {"insufficient", "unfamiliar"}]
    return {
        "cases": len(results),
        "fields": {k: f"{a}/{b}" for k, (a, b) in fields.items()},
        "unsupported_assertions": sum(len(v["unsupported"]) for v in results.values()),
        "cases_with_unsupported": sorted(k for k, v in results.items() if v["unsupported"]),
        "weak_cases_abstaining": f"{sum(1 for k in weak if results[k]['abstained'])}/{len(weak)}",
        "missed_alerts": sorted(
            k for k, v in results.items() if v.get("fields") and not v["fields"]["verdict"]
        ),
    }

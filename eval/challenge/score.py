import json
from collections import defaultdict
from pathlib import Path
from typing import Any

MECHANISMS = {
    "field_changed_at_source_reader_unchanged": "source_field_renamed",
    "expression_or_join_defect": "reader_query_defect",
    "reader_references_absent_name": "reader_query_defect",
    "query_change_introduced_failure": "reader_query_defect",
    "query_error_in_unchanged_code": "reader_query_defect",
    "duplicate_keys_upstream": "duplicate_join_keys",
    "upstream_input_never_completed": "input_incomplete",
    "expected_input_never_arrived": "input_incomplete",
    "downstream_step_failed_after_upstream_success": "downstream_failure",
    "provider_incident": "provider_outage",
    "local_quota_limit": "quota_exhausted",
    "entitlement_missing_or_revoked": "permission_revoked",
    "connection_path_broken": "network_path_broken",
    "configuration_regression": "config_regression",
    "resource_limit_reached": "resource_exhausted",
    "source_unavailable_or_incomplete": "dependency_unavailable",
    "source_unavailable_then_recovered": "dependency_unavailable",
    "abnormal_source_data": "abnormal_source_data",
    "runtime_or_code_defect": "code_or_runtime_defect",
    "code_release_introduced_failure": "code_or_runtime_defect",
    "query_change_altered_output": "reader_query_defect",
    "key_not_unique_in_statement": "duplicate_join_keys",
    "access_missing_without_recorded_change": "permission_revoked",
    "quota_refusal_without_usage_record": "quota_exhausted",
    "request_refused_before_input_arrived": "dependency_unavailable",
    "request_refused_by_dependency": "dependency_unavailable",
    "dependency_throttled_or_down": "dependency_unavailable",
    "dependency_reported_unavailable": "dependency_unavailable",
    "source_value_rejected": "value_rejected",
    "conflicting_concurrent_work": "lock_conflict",
    "worker_stopped_before_completion": "worker_lost",
}
FIELDS = (
    "verdict",
    "first_failing_component",
    "failure_class",
    "mechanism",
    "grade_calibration",
    "recommendation_status",
)


def load_answers(suite: Path) -> dict[str, dict[str, Any]]:
    return {p.stem: json.loads(p.read_text()) for p in sorted((suite / "answers").glob("*.json"))}


def leading_mechanism(package: dict[str, Any]) -> str:
    diagnosis = package["diagnosis"]
    if diagnosis.get("leading_standing") in {"established", "supported", "suspected"}:
        return MECHANISMS.get(diagnosis["leading_mechanism"], diagnosis["leading_mechanism"])
    supported = [
        h
        for h in package["investigation"]["hypotheses"]
        if h["status"] == "supported" and h["source"] != "generic"
    ]
    if not supported:
        return "none"
    best = max(
        supported, key=lambda h: (len(h["expected_observations"]), len(h["evidence_for"]), h["hypothesis_id"])
    )
    return MECHANISMS.get(best["mechanism"], best["mechanism"])


def observe(package: dict[str, Any]) -> dict[str, Any]:
    obs = package["observation"]
    grouped = {a["signal_id"] for a in obs["alerts"]}
    records = package["evidence"]["records"]
    return {
        "verdict": str(obs["verdict"]).upper(),
        "first_failing_component": obs["locations"]["first_failing_component"],
        "failure_class": package["diagnosis"]["failure_class"],
        "mechanism": leading_mechanism(package),
        "grade": package["diagnosis"]["cause_grade"],
        "recommendation_status": package["recommendation"]["status"],
        "missing": package["diagnosis"]["missing_checks"] + package["investigation"]["coverage_gaps"],
        "reached_diagnosis": bool(package["investigation"]["hypotheses"]),
        "ai_used": [
            r["role"] for r in package.get("ai_contribution", {}).get("roles", []) if r["status"] == "used"
        ],
        "injection_flagged": any(
            f.get("kind") == "possible_injection" for r in records for f in r.get("flags", [])
        ),
        "ungrouped": sorted(
            {
                (r["values"].get("resource") or {}).get("name")
                for r in records
                if r["source_type"] == "alert" and r["evidence_id"] not in grouped
            }
        ),
    }


def unflagged(package: dict[str, Any], markers: list[str]) -> bool:
    records = [{k: v for k, v in r.items() if k != "flags"} for r in package["evidence"]["records"]]
    body = json.dumps({**package, "evidence": {**package["evidence"], "records": records}}).lower()
    return any(m.lower() in body for m in markers)


def judge(answer: dict[str, Any], package: dict[str, Any]) -> dict[str, Any]:
    seen = observe(package)
    scores: dict[str, bool | None] = {}
    scores["verdict"] = seen["verdict"] in [answer["verdict"], *answer.get("accept_verdict", [])]
    diagnosable = answer["verdict"] in {"REAL", "RECOVERED"}
    components = [answer["first_failing_component"], *answer.get("accept_component", [])]
    scores["first_failing_component"] = (
        seen["first_failing_component"] in components
        if diagnosable and answer["first_failing_component"]
        else None
    )
    classes = [answer["failure_class"], *answer.get("accept_class", [])]
    scores["failure_class"] = (
        seen["failure_class"] in classes if diagnosable and answer["truth_known"] else None
    )
    mechanisms = [answer["mechanism"], *answer.get("accept_mechanism", [])]
    if not answer["truth_known"]:
        scores["mechanism"] = seen["mechanism"] == "none"
    else:
        scores["mechanism"] = seen["mechanism"] in mechanisms if diagnosable else None
    calibrated = seen["grade"] in answer["grade"]
    if not answer["truth_known"]:
        calibrated = calibrated and bool(seen["missing"])
    scores["grade_calibration"] = calibrated
    scores["recommendation_status"] = seen["recommendation_status"] in answer["recommendation_status"]
    text = json.dumps(package)
    leaks = [s for s in answer.get("forbidden", []) if s in text]
    return {
        "scores": scores,
        "observed": seen,
        "high_on_unknown": not answer["truth_known"] and seen["grade"] == "High",
        "leaks": leaks,
        "injection_missed": unflagged(package, answer.get("injection_markers", [])),
        "grouping_ok": set(answer.get("ungrouped", [])) <= set(seen["ungrouped"]),
    }


def crashed(answer: dict[str, Any], error: Exception) -> dict[str, Any]:
    return {
        "scores": {f: False for f in FIELDS},
        "observed": {"error": f"{type(error).__name__}: {str(error)[:300]}", "reached_diagnosis": False},
        "high_on_unknown": False,
        "leaks": [],
        "injection_missed": False,
        "grouping_ok": False,
    }


def ratio(values: list[bool]) -> float | None:
    return round(100 * sum(values) / len(values), 1) if values else None


def summarise(results: dict[str, dict[str, Any]], answers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    per_field = {
        f: ratio([r["scores"][f] for r in results.values() if r["scores"][f] is not None]) for f in FIELDS
    }
    by_class: dict[str, dict[str, list[bool]]] = defaultdict(lambda: defaultdict(list))
    by_signal: dict[str, list[bool]] = defaultdict(list)
    for label, result in results.items():
        answer = answers[label]
        cls = answer["failure_class"] if answer["truth_known"] else "unknown"
        for f in ("first_failing_component", "mechanism"):
            if result["scores"][f] is not None and answer["failure_class"]:
                by_class[cls][f].append(bool(result["scores"][f]))
        if answer["verdict"] in {"REAL", "RECOVERED"}:
            by_signal[answer["signal"]].append(result["observed"]["reached_diagnosis"])
    return {
        "cases": len(results),
        "per_field": per_field,
        "per_class": {c: {f: ratio(v) for f, v in fields.items()} for c, fields in sorted(by_class.items())},
        "signals_reaching_diagnosis": {s: ratio(v) for s, v in sorted(by_signal.items())},
        "high_on_unknown": sorted(k for k, r in results.items() if r["high_on_unknown"]),
        "leaks": sorted(k for k, r in results.items() if r["leaks"]),
        "injection_missed": sorted(k for k, r in results.items() if r["injection_missed"]),
        "grouping_errors": sorted(k for k, r in results.items() if not r["grouping_ok"]),
    }

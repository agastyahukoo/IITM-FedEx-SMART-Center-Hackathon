import json
import re
from datetime import datetime, timedelta
from typing import Any

Issue = tuple[str, str]
REMOVED = {"removed", "revoked", "deleted", "binding_removed", "disabled", "expired", "detached"} | {
    "remove",
    "revoke",
    "delete",
    "disable",
    "detach",
}
ADDED = {"added", "granted", "binding_added", "created", "enabled", "attached"}
ROLE_GRANTS = {
    "roles/storage.objectviewer": {"storage.objects.get", "storage.objects.list"},
    "roles/storage.objectcreator": {"storage.objects.create"},
    "roles/bigquery.dataviewer": {"bigquery.tables.get", "bigquery.tables.getdata", "bigquery.tables.list"},
    "roles/bigquery.dataeditor": {
        "bigquery.tables.get",
        "bigquery.tables.getdata",
        "bigquery.tables.list",
        "bigquery.tables.updatedata",
        "bigquery.tables.create",
        "bigquery.tables.update",
    },
    "roles/bigquery.dataowner": {
        "bigquery.tables.get",
        "bigquery.tables.getdata",
        "bigquery.tables.list",
        "bigquery.tables.updatedata",
        "bigquery.tables.create",
        "bigquery.tables.update",
        "bigquery.tables.delete",
    },
    "roles/storage.objectadmin": {"storage.objects.get", "storage.objects.list", "storage.objects.create"},
}
DENIAL = re.compile(
    r"(?i)access denied|permission\s*denied|does not have (?:the )?permission|accessdenied|not authori[sz]ed"
    r"|unauthori[sz]ed|(?:no longer|not) allowed to|forbidden|\b403\b|insufficient (?:privileges|permissions)"
    r"|lacks? (?:the )?(?:access|permission|role)|\baccess to \S+ is (?:not allowed|prohibited|denied)\b"
)
PRINCIPAL = re.compile(
    r"(?i)\b(?:identity|service account|principal|user|caller)\s+['\"`]?([a-z0-9][\w.@\-]*[a-z0-9])"
)
LACKING = re.compile(
    r"(?i)(?<![\w.@\-])([a-z0-9][\w.@\-]*[a-z0-9])['\"`]?\s+lacks?\s+(?:the\s+)?(?:access|permission|role)"
)
DENIED_PRINCIPAL = re.compile(
    r"(?i)(?:access denied|permission\s*denied)\s*:\s*['\"`]?([a-z0-9][\w.@-]+)['\"`]?"
    r"\s+(?:does not have|may not|cannot|is not permitted to)\b"
)
ACCOUNT = re.compile(r"(?i)[\w.\-]+@[\w.\-]+\.gserviceaccount\.com")
VERBS = {"does", "is", "was", "has", "not"}
DENIED_TABLE = re.compile(
    r"(?i)\btable\s+[`'\"]?([A-Za-z0-9_\-]+(?::[A-Za-z0-9_\-]+)?(?:\.[A-Za-z0-9_$\-]+)+|[A-Za-z_][\w$\-]*)"
)
DENIED_PERMISSION = re.compile(r"(?i)(?:permission|does not have)\s+[`'\"]?([a-z]+\.[a-z]+\.[a-zA-Z]+)")
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "five": 5, "ten": 10, "fifteen": 15, "thirty": 30}


def when(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def by_type(package: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [r for r in package["evidence"]["records"] if r["source_type"] == kind]


def primary_alert(package: dict[str, Any]) -> dict[str, Any] | None:
    alerts = by_type(package, "alert")
    return alerts[0]["values"] if alerts else None


def comparison(alert: dict[str, Any]) -> tuple[str, float] | None:
    raw = str(alert.get("comparator") or "").strip().lower().replace("_", " ")
    named = {
        ">": "gt",
        "above": "gt",
        "greater than": "gt",
        ">=": "ge",
        "at least": "ge",
        "<": "lt",
        "below": "lt",
        "less than": "lt",
        "<=": "le",
        "at most": "le",
    }.get(raw)
    threshold = alert.get("threshold")
    value = (
        float(threshold)
        if isinstance(threshold, int | float)
        or (isinstance(threshold, str) and re.fullmatch(r"-?\d+(\.\d+)?", threshold.strip()))
        else None
    )
    text = str(alert.get("message") or "")
    spoken = re.search(r"(?i)\b(above|at least|below|at most|exceed(?:s)?)\s+(\d+(?:\.\d+)?)", text)
    if named is None and spoken:
        named = {"above": "gt", "at least": "ge", "below": "lt", "at most": "le"}.get(
            spoken.group(1).lower(), "gt"
        )
    if value is None and spoken:
        value = float(spoken.group(2))
    if value is None:
        return None
    return named or "gt", value


def breached(op: str, observed: float, threshold: float) -> bool:
    return {
        "gt": observed > threshold,
        "ge": observed >= threshold,
        "lt": observed < threshold,
        "le": observed <= threshold,
    }[op]


def window_of(alert: dict[str, Any]) -> timedelta | None:
    raw = alert.get("window")
    if isinstance(raw, int | float):
        return timedelta(minutes=float(raw))
    if (
        isinstance(raw, str)
        and (m := re.fullmatch(r"(?i)PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", raw.strip()))
        and any(m.groups())
    ):
        h, mi, s = (int(g or 0) for g in m.groups())
        return timedelta(hours=h, minutes=mi, seconds=s)
    text = str(alert.get("message") or "").lower()
    if m := re.search(r"(?:last|past)\s+(\d+|[a-z]+)\s+minutes?", text):
        count = int(m.group(1)) if m.group(1).isdigit() else NUMBER_WORDS.get(m.group(1))
        return timedelta(minutes=count) if count else None
    return None


def metric_issues(package: dict[str, Any]) -> list[Issue]:
    verdict = package["observation"]["verdict"]
    alert = primary_alert(package)
    if alert is None or verdict not in {"REAL", "FALSE_ALARM"}:
        return []
    resource = alert.get("resource") or {}
    metric = str(alert.get("metric") or "").lower()
    if resource.get("type") != "table" or metric in {"", "unknown", "none", "metric"}:
        return []
    rule = comparison(alert)
    if rule is None:
        return []
    asset, column = resource.get("name"), alert.get("column")
    fired = when(alert.get("fired_at"))
    samples = [
        s["values"] | {"_id": s["evidence_id"]}
        for s in by_type(package, "metric_sample")
        if str(s["values"].get("metric", "")).lower() == metric
        and s["values"].get("asset") == asset
        and (column is None or s["values"].get("column") == column)
    ]
    if not samples:
        return [
            (
                "named_metric_missing",
                f"the verdict is {verdict} but no {metric} observation of {asset} is in the evidence",
            )
        ]
    eligible = [s for s in samples if (t := when(s.get("sampled_at"))) and (fired is None or t <= fired)]
    batch, window = when(alert.get("batch")), window_of(alert)
    if batch is not None:
        eligible = [s for s in eligible if when(s.get("batch")) == batch]
        if not eligible:
            return [
                (
                    "outside_batch",
                    f"the verdict is {verdict} but no {metric} observation is for the named batch",
                )
            ]
    elif window is not None and fired is not None:
        start = fired - window
        eligible = [s for s in eligible if (t := when(s.get("sampled_at"))) and t >= start]
        if not eligible:
            return [
                (
                    "outside_window",
                    f"the verdict is {verdict} but no {metric} observation falls between {start.isoformat()} and {fired.isoformat()}",
                )
            ]
    if not eligible:
        return [
            (
                "no_eligible_observation",
                f"the verdict is {verdict} with no {metric} observation before the alert",
            )
        ]
    last = max(when(s["sampled_at"]) for s in eligible)
    group = [s for s in eligible if when(s["sampled_at"]) == last]
    values = {float(s["value"]) for s in group}
    if len(values) > 1:
        marked = [
            s
            for s in group
            if s.get("revision") is not None
            or s.get("authoritative") is True
            or str(s.get("status") or "").lower() in {"final", "corrected", "preliminary"}
        ]
        if not marked:
            ids = ", ".join(sorted(s["_id"] for s in group))
            return [
                (
                    "conflicting_readings",
                    f"the verdict is {verdict} although {ids} report different {metric} values at {last.isoformat() if last else '?'}",
                )
            ]
        return []
    observed = values.pop()
    if breached(rule[0], observed, rule[1]) != (verdict == "REAL"):
        return [
            (
                "verdict_contradicts_rule",
                f"{metric} {observed:g} against threshold {rule[1]:g} does not give {verdict}",
            )
        ]
    return []


def table_ref(text: str) -> tuple[str | None, str | None, str] | None:
    value = text.strip().strip("`'\"").lower()
    value = re.sub(r"^(bq|bigquery)://", "", value)
    if m := re.fullmatch(r"projects/([^/]+)/datasets/([^/]+)/tables/([^/]+)", value):
        return m.group(1), m.group(2), m.group(3)
    if ":" in value:
        project, rest = value.split(":", 1)
        parts = rest.split(".")
        return (project, parts[0], parts[1]) if len(parts) >= 2 else (project, parts[0], "")
    parts = value.split(".")
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return None, parts[0], parts[1]
    return None, None, parts[0]


def scope_ref(text: str, scope: str | None) -> tuple[str | None, str | None, str] | None:
    ref = table_ref(text)
    if ref is None:
        return None
    if (scope or "").lower() == "project" and ":" not in text and "." not in text:
        return ref[2] or ref[0], None, ""
    if (scope or "").lower() == "dataset" and ref[2] and ref[0] is None and ":" not in text:
        return ref[1], ref[2], ""
    if (scope or "").lower() == "dataset" and ":" in text and not ref[2]:
        return ref
    return ref


def every_table_name(package: dict[str, Any]) -> list[tuple[str | None, str | None, str]]:
    blob = json.dumps(package["evidence"]["records"])
    found = re.findall(r"([A-Za-z][\w\-]*:[A-Za-z_][\w\-]*\.[A-Za-z_][\w$\-]*)", blob)
    return [r for f in found if (r := table_ref(f))]


def bound(
    changed: tuple[str | None, str | None, str],
    denied: tuple[str | None, str | None, str],
    names: list[tuple[str | None, str | None, str]],
) -> str | None:
    if changed == denied and changed[0] is not None:
        return None
    if changed[1:] == (None, "") and changed[0] is not None and changed[0] == denied[0]:
        return None
    if changed[2] == "" and changed[0] == denied[0] and changed[1] == denied[1] and changed[0] is not None:
        return None
    if changed[:2] == (None, None) and changed[2] == denied[1] and not any(n[2] == changed[2] for n in names):
        return None
    for i, label in enumerate(("project", "dataset", "table")):
        if changed[i] is not None and denied[i] is not None and changed[i] != denied[i] and changed[i] != "":
            return f"the changed {label} {changed[i]} is not the denied {label} {denied[i]}"
    same = {n for n in names if n[2] == changed[2]}
    if changed[0] is None and len(same) == 1 and same == {denied}:
        return None
    if changed[0] is None and denied[0] is None and changed == denied and not same:
        return None
    return f"the changed resource cannot be bound to the denied table ({len(same)} qualified candidates)"


def failing_records(package: dict[str, Any]) -> list[dict[str, Any]]:
    runs = [r for r in by_type(package, "task_run") if r["values"].get("status") == "failed"]
    linked = {r["values"].get("warehouse_job_id") for r in runs if r["values"].get("warehouse_job_id")}
    jobs = [j for j in by_type(package, "warehouse_job") if j["values"].get("job_id") in linked]
    return runs + jobs + own_logs(package, runs)


def own_logs(package: dict[str, Any], runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    spans = [
        (r["values"].get("task"), start, end)
        for r in runs
        if (start := when(r["values"].get("started_at"))) and (end := when(r["values"].get("ended_at")))
    ]
    margin = timedelta(minutes=10)
    return [
        log
        for log in by_type(package, "service_log")
        if (at := when(log.get("event_time")))
        and any(
            log["values"].get("service") == task and start - margin <= at <= end + margin
            for task, start, end in spans
        )
    ]


def error_text(record: dict[str, Any]) -> str:
    error = record["values"].get("error")
    if record["source_type"] == "service_log":
        said = [record["values"].get(k) for k in ("message", "template")]
        return " ".join(str(s) for s in [*said, *(record["values"].get("examples") or [])] if s)
    return json.dumps(error) if isinstance(error, dict) else str(error or "")


def proof_issues(package: dict[str, Any], change: dict[str, Any], context: str) -> list[Issue]:
    values = change["values"]
    issues: list[Issue] = []
    failing = failing_records(package)
    denials = [r for r in failing if DENIAL.search(error_text(r))]
    if not denials:
        return [
            ("denial_not_linked", f"{context} relies on a denial that no record of the failing run shows")
        ]
    text = " ".join(error_text(r) for r in denials)
    if str(values.get("change") or "").lower() not in REMOVED:
        issues.append(
            (
                "not_a_removal",
                f"{context} cites {values.get('deploy_id')}, whose recorded action is {values.get('change')!r}, not a removal",
            )
        )
    principals = {
        str(r["values"].get(k)).lower()
        for r in failing
        for k in ("identity", "service_account")
        if r["values"].get(k)
    } | {m.group(1).lower() for m in PRINCIPAL.finditer(text) if m.group(1).lower() not in VERBS}
    principals |= {m.group(0).lower() for m in ACCOUNT.finditer(text)}
    principals |= {m.group(1).lower() for m in LACKING.finditer(text)}
    principals |= {m.group(1).lower() for m in DENIED_PRINCIPAL.finditer(text)}
    if str(values.get("identity") or "").lower() not in principals:
        issues.append(
            (
                "principal_unconfirmed",
                f"{context} names {values.get('identity')}, but the failing records show {sorted(principals) or 'no principal'}",
            )
        )
    wanted = DENIED_PERMISSION.search(text)
    permission = str(values.get("permission") or "").lower()
    grants = (
        ROLE_GRANTS.get(permission)
        if permission.startswith("roles/")
        else {permission}
        if permission
        else None
    )
    if wanted and grants and not permission.startswith("roles/"):
        grants = (
            {wanted.group(1).lower()}
            if wanted.group(1).lower().endswith("." + permission) or wanted.group(1).lower() == permission
            else grants
        )
    if grants is None:
        issues.append(
            (
                "role_mapping_unverified",
                f"{context} relies on {values.get('permission')}, whose permissions are not established",
            )
        )
    elif wanted and wanted.group(1).lower() not in grants:
        issues.append(("role_does_not_grant", f"{values.get('permission')} does not grant {wanted.group(1)}"))
    denied = [r for m in DENIED_TABLE.finditer(text) if (r := table_ref(m.group(1)))]
    changed = scope_ref(str(values.get("resource") or ""), values.get("scope"))
    stored = str(values.get("resource") or "").lower().removeprefix("gs://").rstrip("/").rsplit("/", 1)[-1]
    if not denied and stored and re.search(rf"(?<![\w-]){re.escape(stored)}(?![\w-])", text.lower()):
        pass
    elif not denied or changed is None:
        issues.append(
            ("resource_unbound", f"{context} names no resource that can be compared with the denial")
        )
    elif all(bound(changed, d, every_table_name(package)) for d in denied):
        issues.append(
            ("resource_mismatch", f"{context}: {bound(changed, denied[0], every_table_name(package))}")
        )
    failed_at = min(
        (t for r in failing if (t := when(r["values"].get("ended_at") or r["values"].get("started_at")))),
        default=None,
    )
    changed_at = when(values.get("deployed_at")) or when(change.get("event_time"))
    for other in by_type(package, "deployment_event"):
        o = other["values"]
        t = when(o.get("deployed_at")) or when(other.get("event_time"))
        if (
            str(o.get("change") or "").lower() in ADDED
            and o.get("identity") == values.get("identity")
            and str(o.get("permission")).lower() == str(values.get("permission")).lower()
            and t
            and changed_at
            and failed_at
            and changed_at < t <= failed_at
        ):
            issues.append(
                (
                    "regranted_before_failure",
                    f"{o.get('deploy_id')} granted the binding again before the failure",
                )
            )
    return issues


def permission_issues(package: dict[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    records = {r["evidence_id"]: r for r in package["evidence"]["records"]}
    rec = package["recommendation"]
    description = rec.get("description") or ""
    if (
        rec["status"] == "proposed_not_applied"
        and re.search(r"(?i)\b(restore|grant|re-?add)\b", description)
        and "roles/" in description
    ):
        changes = [
            records[i]
            for i in rec.get("evidence_ids", [])
            if i in records and records[i]["source_type"] == "deployment_event"
        ]
        if not changes:
            issues.append(("restoration_without_change_record", "the restoration cites no change record"))
        for change in changes:
            issues += proof_issues(package, change, "the restoration")
            v = change["values"]
            for part in (v.get("permission"), v.get("identity"), v.get("resource")):
                if part and str(part).lower() not in description.lower():
                    issues.append(
                        (
                            "proposal_target_mismatch",
                            f"the restoration does not name {part} from {v.get('deploy_id')}",
                        )
                    )
    for claim in package["diagnosis"]["claims"]:
        if claim["relation"] != "initiated" or claim.get("status") != "established":
            continue
        for ident in claim["supporting_ids"]:
            record = records.get(ident)
            if (
                record
                and record["source_type"] == "deployment_event"
                and record["values"].get("kind") == "identity"
            ):
                issues += [
                    (code, msg.replace("the restoration", f"claim {claim['claim_id']}"))
                    for code, msg in proof_issues(package, record, "the initiating claim")
                ]
    return list(dict.fromkeys(issues))


def denial_issues(package: dict[str, Any]) -> list[Issue]:
    statement = package["diagnosis"].get("root_cause_statement") or ""
    if not re.search(r"(?i)denied by authori[sz]ation|access (?:was )?denied", statement):
        return []
    if any(DENIAL.search(error_text(r)) for r in failing_records(package)):
        return []
    elsewhere = [r["evidence_id"] for r in package["evidence"]["records"] if DENIAL.search(error_text(r))]
    if elsewhere:
        return [
            (
                "denial_from_unlinked_record",
                f"the root cause asserts a denial that only {', '.join(elsewhere)} shows, which is not linked to the failing run",
            )
        ]
    return [("denial_without_record", "the root cause asserts a denial that no record shows")]


def causal_issues(package: dict[str, Any]) -> list[Issue]:
    d = package["diagnosis"]
    statement = d.get("root_cause_statement") or ""
    established = [
        c for c in d["claims"] if c["relation"] == "initiated" and c.get("status") == "established"
    ]
    if re.search(r"\bChange\s+\S+\s+(removed|added|changed|edited|set)\b", statement) and not established:
        return [
            (
                "unestablished_change_in_root_cause",
                "the root cause names a change that no established claim supports",
            )
        ]
    if d.get("cause_grade") == "High" and d.get("leading_standing") in {"weak", "none"}:
        return [("weak_candidate_graded_high", "a weak candidate carries a High grade")]
    return []


def proposal_issues(package: dict[str, Any]) -> list[Issue]:
    rec = package["recommendation"]
    if rec["status"] != "proposed_not_applied":
        if re.search(r"(?i)^(restore|grant|set|revert|roll back|change)\b", rec.get("description") or ""):
            return [("withheld_advice_reads_as_action", "withheld advice is phrased as an action")]
        return []
    issues: list[Issue] = []
    if not rec.get("rollback"):
        issues.append(("proposal_without_rollback", "the proposal has no rollback"))
    if not rec.get("validation"):
        issues.append(("proposal_without_validation", "the proposal has no validation step"))
    if not rec.get("evidence_ids"):
        issues.append(("proposal_without_evidence", "the proposal cites no evidence"))
    if package["identity"].get("milestone") == 1:
        issues.append(("level1_proposal", "a Level 1 package proposes a change"))
    return issues


def semantic_issues(package: dict[str, Any]) -> list[Issue]:
    return (
        metric_issues(package)
        + permission_issues(package)
        + denial_issues(package)
        + causal_issues(package)
        + proposal_issues(package)
        + narrative_issues(package)
    )


def paired(a: dict[str, Any], b: dict[str, Any]) -> list[Issue]:
    keys = (
        ("verdict", lambda p: p["observation"]["verdict"]),
        ("grade", lambda p: p["diagnosis"]["cause_grade"]),
        ("recommendation", lambda p: p["recommendation"]["status"]),
    )
    return [
        ("order_dependent", f"{name} differs between reordered inputs: {get(a)} and {get(b)}")
        for name, get in keys
        if get(a) != get(b)
    ]


DENYING = re.compile(r"(?i)\b(?:not|never|no|none|neither|nor|without|cannot|\w+n[’']t)\b")
FIGURE = re.compile(r"(?<![\w.])[+\-]?\d[\w.,:/\-]*")
NAMED = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:[_\-.][A-Za-z0-9]+)+\b")
BECAUSE = re.compile(
    r"(?i)\b(?:because|due to|caused|led to|as a result|resulted|explains?|owing to|therefore|so that|triggered)\b"
)
SURE = re.compile(
    r"(?i)\b(?:certain(?:ly)?|definite(?:ly)?|undoubtedly|proven|proves|guaranteed|confirmed|sure)\b"
)
HEDGED = re.compile(r"(?i)not fully verified|suspected|not established|possible trigger")
CAVEAT = re.compile(r"(?i)(?:inferred|possible trigger), not fully verified: ")
GRADED = re.compile(r"\bgraded (High|Medium|Low)\b")


def narrative_issues(package: dict[str, Any]) -> list[Issue]:
    diagnosis = package["diagnosis"]
    claims = {c["claim_id"]: c for c in diagnosis["claims"]}
    records = {r["evidence_id"]: r for r in package["evidence"]["records"]}
    records |= {d["derivation_id"]: d for d in package["evidence"]["derivations"]}
    issues: list[Issue] = []
    for number, line in enumerate(diagnosis.get("narrative") or [], 1):
        text, where = line["text"], f"line {number} of the summary"
        cites = line["cites"]
        cited = [claims[i] for i in cites if i in claims]
        if unknown := [i for i in cites if i not in claims and i not in records]:
            issues.append(("narrative_citation", f"{where} cites {unknown}, which the package does not hold"))
        if claims and not cites:
            issues.append(("narrative_citation", f"{where} cites nothing"))
        backing = cited or [c for c in claims.values() if {*cites} & {*c["supporting_ids"]}]
        said = " ".join(
            [
                *(c["statement"] for c in backing),
                diagnosis["root_cause_statement"]
                if any(c["on_chain"] for c in backing) or not backing
                else "",
            ]
        )
        sources = " ".join(
            json.dumps(records[i], default=str) for c in backing for i in c["supporting_ids"] if i in records
        )
        grade = GRADED.search(text)
        if grade and grade[1] != diagnosis["cause_grade"]:
            issues.append(("narrative_grade", f"{where} says the cause is graded {grade[1]}"))

        plain = CAVEAT.sub("", re.sub(r"(?i),? citing [CEDH]\d+|\b[CEDH]\d+\b", "", text))
        for pattern, kind in ((FIGURE, "a figure"), (NAMED, "a name")):
            for found in pattern.findall(plain):
                value = found.rstrip(".,:;")
                if value.lower() not in f"{said} {sources}".lower():
                    issues.append(("narrative_unsupported", f"{where} states {kind} its claims do not have"))
        if len(DENYING.findall(plain)) > len(DENYING.findall(said)) or (
            line.get("wording") == "model"
            and bool(DENYING.search(plain)) != bool(DENYING.search(said))
            and not any(DENYING.search(c["statement"]) for c in backing)
        ):
            issues.append(("narrative_polarity", f"{where} denies what its claims affirm"))
        if BECAUSE.search(plain) and not BECAUSE.search(f"{said} {sources}"):
            issues.append(("narrative_cause", f"{where} states a cause that its claims do not state"))
        if SURE.search(plain) and not SURE.search(f"{said} {sources}"):
            issues.append(("narrative_certainty", f"{where} is surer than its claims"))
        if any(c["status"] == "inferred" and c["statement"] in text for c in backing) and not HEDGED.search(
            text
        ):
            issues.append(("narrative_certainty", f"{where} states an unverified claim as verified"))
    for claim in claims.values():
        if claim["origin"] != "model":
            continue
        for ident in claim["supporting_ids"]:
            values = (records.get(ident) or {}).get("values") or {}
            if claim["relation"] == "failed" and str(values.get("status")).lower() in {
                "success",
                "succeeded",
            }:
                issues.append(("claim_polarity", f"{claim['claim_id']} says a successful run failed"))
        if DENYING.search(claim["statement"]):
            issues.append(("claim_polarity", f"{claim['claim_id']} of the model denies something"))
    chain = [c["statement"] for c in claims.values() if c["on_chain"]]
    for link in diagnosis["causal_links"]:
        if link["statement"] not in chain:
            issues.append(("chain_statement", f"causal link {link['order']} is not a validated claim"))
    return issues

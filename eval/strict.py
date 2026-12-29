import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Any

from eval.claimcheck import unsupported
from eval.semantic import DENIAL, error_text, failing_records, proof_issues, semantic_issues, when
from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import ChangeKind, Operation, ProposedChange
from tracer.rehearsal.plan import Unready
from tracer.worker.analysis.eligibility import rebuilt, side_of
from tracer.worker.analysis.equivalence import BUSINESS, CANONICAL, NAMING
from tracer.worker.analysis.patch import block_around, render
from tracer.worker.analysis.rehearse import applied, full_text
from tracer.worker.analysis.rewrite import Source, Unsafe, rename_column
from tracer.worker.analysis.runs import job_links
from tracer.worker.book import EvidenceBook

OLD_FIELD = re.compile(
    r"(?i)\b(?:old|older|previous|prior|former|earlier|original)\s+\w+|\bthe (?:former|first)\b"
)
NEW_FIELD = re.compile(
    r"(?i)\b(?:new|newer|current|latest|replacement)\s+\w+|\bthe (?:latter|second|replacement)\b"
)
EXCEPTION = re.compile(
    r"(?i)\b(?:both|same|unchanged)\b[^.;!?\n]*?"
    r"((?:,\s*(?:with|though|although)|\b(?:except|unless|apart from|other than|but|while|whereas)|\()"
    r"[^.;!?\n]*)"
)
QUALIFIES = re.compile(
    r"(?i)\b(?:per|before|after|includ\w*|exclud\w*|without|revers\w*|polarity|signs?|negat\w*|invert\w*|opposite"
    r"|differ\w*|not|gross|net|freight|tax|vat|dut(?:y|ies)|refund\w*|return\w*|doubl\w*|times)\b"
)
PLACEHOLDERS = {
    "",
    "unknown",
    "n/a",
    "na",
    "none",
    "null",
    "nan",
    "tbd",
    "missing",
    "unavailable",
    "not available",
}
NUMERIC = re.compile(
    r"(?i)^(?:big|small|tiny|byte)?int(?:eger|64)?\b|^float|^(?:big)?(?:numeric|decimal)|^double"
)
SPARE = {"reconciliation", "previous"}
CLAUSE_END = re.compile(r"(?i)[.;!?](?:\s|$)|\n|,\s|\b(?:and|but|while|whereas)\b")
ABOUT_NAMES = frozenset(
    re.findall(r"\w+", "the a is was no longer emitted published gone old new field column name value")
)

PERMISSION = {"entitlement_missing_or_revoked", "access_missing_without_recorded_change"}
MISSED = {"missed_safe_edit", "unexplained_refusal"}
CHANGE_REF = re.compile(r"\bchange\s+([\w.-]+\d[\w.-]*)\b", re.I)


def sources_of(
    cited: list[str],
    records: dict[str, dict[str, Any]],
    derivations: dict[str, list[str]],
    path: frozenset[str] = frozenset(),
) -> set[str] | None:
    found = set()
    for ident in cited:
        if ident in records:
            found.add(ident)
        elif (
            ident in path
            or not derivations.get(ident)
            or (sources := sources_of(derivations[ident], records, derivations, path | {ident})) is None
        ):
            return None
        else:
            found.update(sources)
    return found


def rename_matches(
    change: ProposedChange,
    cited: list[Evidence],
    sources: list[Evidence],
    premises: dict[str, str],
) -> tuple[str, str, str] | None:
    if not change.line or not change.file or premises.get("output_preserved") != "supported":
        return None
    meaning = [standing for key, standing in premises.items() if key.startswith("same_")]
    if not meaning or any(standing != "supported" for standing in meaning):
        return None
    schema = {
        str(r.values["table"]): {
            str(column["name"]) for column in r.values.get("columns", []) if column.get("name")
        }
        for r in sources
        if r.source_type == "schema_snapshot" and r.values.get("table")
    }
    contracts = [r for r in cited if r.source_type == "data_contract" and r.values.get("asset")]
    mappings = {
        (str(r.values["asset"]), str(field.get("replaces") or field.get("equivalent_to")), str(field["name"]))
        for r in contracts
        for field in r.values.get("fields", [])
        if field.get("name") and (field.get("replaces") or field.get("equivalent_to"))
    }
    for current in contracts:
        for prior in contracts:
            if (
                prior.event_time
                and current.event_time
                and prior.event_time < current.event_time
                and (prior.values["asset"] == current.values["asset"])
            ):
                mappings.update(
                    (str(current.values["asset"]), old["name"], new["name"])
                    for old in prior.values.get("fields", [])
                    for new in current.values.get("fields", [])
                    if old.get("name")
                    and new.get("name")
                    and old.get("metric_definition")
                    and old["metric_definition"] == new.get("metric_definition")
                )
    for file in cited:
        if file.source_type != "repo_file" or file.revision != change.revision:
            continue
        if (file.values.get("repo"), file.values.get("path")) != (change.repository, change.file):
            continue
        lines, first = block_around(file, change.line)
        for table, old, new in sorted(mappings):
            try:
                source = Source(lines, first, file.values.get("line_count"))
                expected = rename_column(source, change.line, table, old, new, schema)
            except Unsafe:
                continue
            if render(change.file, lines, expected.lines, first, len(lines)) == change.diff:
                return table, old, new
    return None


def attributed(note: str, old: str, new: str) -> list[set[str]]:
    said: list[set[str]] = [set(), set()]
    for clause in CLAUSE_END.split(note):
        named = [
            bool(re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", clause)) or bool(alias.search(clause))
            for name, alias in ((old, OLD_FIELD), (new, NEW_FIELD))
        ]
        if named[0] == named[1]:
            continue
        side = said[0 if named[0] else 1]
        words = {w.lower() for w in re.findall(r"[^\W\d_][\w'’-]*", clause)}
        side.update(words - {old.lower(), new.lower()} - ABOUT_NAMES)
    return said


def failing_time(records: dict[str, dict[str, Any]]) -> Any:
    times = [
        at
        for r in records.values()
        if r["source_type"] == "task_run"
        and r["values"].get("status") == "failed"
        and (at := when(r.get("event_time")))
    ]
    return max(times, default=None)


Finding = dict[str, Any]


def finding(code: str, message: str, evidence_id: str | None = None, **more: Any) -> Finding:
    return {"code": code, "message": message, "evidence_id": evidence_id} | more


def decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None or isinstance(value, dict | list):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


INTEGER = re.compile(r"(?i)^(?:big|small|tiny|byte|medium)?int(?:eger|\d+)?$|^long$")


def outside_type(amount: Decimal, kind: str) -> str:
    if INTEGER.match(kind.strip()):
        if amount % 1 if abs(amount) < 10**20 else int(amount) != amount:
            return "is not an integer"
        if not -(2**63) <= int(amount) < 2**63:
            return "is outside the integer range"
    return ""


def row_findings(
    item: dict[str, Any], numeric: bool, evidence_id: str, kinds: tuple[str, str] | None = None
) -> list[Finding]:
    rows = item.get("reconciliation")
    if rows is None:
        return []
    said = "the reconciliation sample cannot be used"

    def bad(row: int | None, reason: str) -> Finding:
        where = f" at row {row}" if row else ""
        return finding(
            "malformed_sample",
            f"{said}{where}: {reason}",
            evidence_id,
            field=item["name"],
            row=row,
            reason=reason,
        )

    if not isinstance(rows, list) or not rows:
        return [bad(None, "it holds no list of rows")]
    kinds = kinds or ("", "")
    values = [row.get(k) for row in rows if isinstance(row, dict) for k in ("old", "new")]
    numeric = numeric or any(isinstance(v, int | float) and not isinstance(v, bool) for v in values)
    found: list[Finding] = []
    seen: dict[str, tuple[Any, Any]] = {}
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            found.append(bad(number, "it is not a record"))
            continue
        key = row.get("key")
        if (
            not isinstance(key, str | int)
            or isinstance(key, bool)
            or str(key).strip().lower() in PLACEHOLDERS
        ):
            found.append(bad(number, "it has no key"))
            continue
        pair: list[Any] = []
        for side, kind in zip(("old", "new"), kinds, strict=True):
            value = row.get(side)
            text = " ".join(str(value).split())
            if value is None or isinstance(value, dict | list) or text.lower() in PLACEHOLDERS:
                found.append(bad(number, f"its {side} value is missing or a placeholder"))
            elif re.fullmatch(r"(?i)[+-]?(?:nan|inf(?:inity)?)", text):
                found.append(bad(number, f"its {side} value is not finite"))
            elif numeric and decimal(value) is None:
                found.append(bad(number, f"its {side} value is not a number"))
            else:
                amount = decimal(value)
                if amount is not None and (wrong := outside_type(amount, kind)):
                    found.append(bad(number, f"its {side} value {wrong}"))
                pair.append(text if amount is None else amount)
        if len(pair) < 2:
            continue
        if seen.setdefault(str(key).strip(), (pair[0], pair[1])) != (pair[0], pair[1]):
            found.append(bad(number, f"it repeats the key {key} with other values"))
        if pair[0] != pair[1]:
            message = f"the reconciliation sample does not match at row {number}"
            reason = f"{row['old']} is not {row['new']}"
            found.append(
                finding(
                    "sample_mismatch", message, evidence_id, field=item["name"], row=number, reason=reason
                )
            )
    return found


SETS = re.compile(r"include|exclude|exempt|allowed|accepted|components|tags|members|adjustments")


def leaves(value: Any, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], str]:
    if len(path) > 12:
        return {path: "too deep"}
    if isinstance(value, dict):
        return {
            k: v for key, inner in value.items() for k, v in leaves(inner, (*path, str(key).lower())).items()
        }
    if isinstance(value, list):
        parts = [json.dumps(sorted((*k, v) for k, v in leaves(x, path).items())) for x in value]
        free = bool(path) and SETS.search(path[-1]) and not re.search("order|first|prior|preced", path[-1])
        return {path: " ".join(sorted(parts) if free else parts)}
    amount = decimal(value)
    return {path: str(amount.normalize()) if amount is not None else " ".join(str(value).casefold().split())}


def nested_findings(a: dict[str, Any], b: dict[str, Any], evidence_id: str) -> list[Finding]:
    found = []
    for name in sorted((a.keys() | b.keys()) - NAMING - SPARE - CANONICAL.keys()):
        old, new = a.get(name), b.get(name)
        if not isinstance(old, dict | list) and not isinstance(new, dict | list):
            continue
        was = leaves(old, (name,)) if old is not None else {}
        now = leaves(new, (name,)) if new is not None else {}
        for path in sorted(was.keys() | now.keys()):
            if was.get(path) != now.get(path):
                where = ".".join(path)
                reason = f"{was.get(path, 'not stated')} before, {now.get(path, 'not stated')} now"
                found.append(
                    finding(
                        "nested_rule",
                        f"the contracts differ on {where}",
                        evidence_id,
                        field=where,
                        reason=reason,
                    )
                )
    return found


TABLE_KEYS = re.compile(r"(?i)rule|definition|meaning|semantic|treatment|polic")
MONEY_CODES = frozenset(["USD", "EUR", "GBP", "INR", "JPY", "CNY", "AUD", "CAD", "CHF", "SGD", "AED"])


def table_findings(
    before: dict[str, Any], after: dict[str, Any], old: str, new: str, ident: str
) -> list[Finding]:
    def rules(contract: dict[str, Any]) -> dict[str, str]:
        other = {str(f.get("name")).lower() for f in contract.get("fields") or [] if isinstance(f, dict)} - {
            old.lower(),
            new.lower(),
        }
        return {
            ".".join("field" if part in {old.lower(), new.lower()} else part for part in path): said
            for key, value in contract.items()
            if TABLE_KEYS.search(key) and value is not None
            for path, said in leaves(value, (key.lower(),)).items()
            if not other & set(path)
        }

    was, now = rules(before), rules(after)
    found = []
    for path in sorted(was.keys() | now.keys()):
        about = "field" in path.split(".") or QUALIFIES.search(f"{was.get(path, '')} {now.get(path, '')}")
        if was.get(path) != now.get(path) and (about or path in was.keys() & now.keys()):
            reason = f"{was.get(path, 'not stated')} before, {now.get(path, 'not stated')} now"
            message = f"the contracts differ on the table rule {path}"
            found.append(finding("table_rule", message, ident, field=path, reason=reason))
    return found


def currency_findings(note: str, sides: list[dict[str, Any]], ident: str) -> list[Finding]:
    held = {
        code
        for side in sides
        for key in ("unit", "currency")
        for code in re.findall(r"[A-Z]{3}", str(side.get(key) or "").upper())
        if code in MONEY_CODES
    }
    said = {code for code in re.findall(r"\b[A-Z]{3}\b", note) if code in MONEY_CODES}
    if not held or said <= held:
        return []
    message = "the contract note names another currency than the fields"
    return [finding("note_currency", message, ident, excerpt=note)]


def note_findings(note: str, old: str, new: str, evidence_id: str) -> list[Finding]:
    apart = attributed(note, old, new)
    if all(apart) and apart[0] != apart[1]:
        message = "the contract note describes the two fields differently"
        return [finding("note_contradiction", message, evidence_id, excerpt=note)]
    for match in EXCEPTION.finditer(note):
        if QUALIFIES.search(match[1]):
            message = "the contract note limits what it says of both fields"
            return [finding("note_exception", message, evidence_id, excerpt=match[0])]
    return []


def contract_findings(
    package: dict[str, Any], records: dict[str, dict[str, Any]], table: str, old: str, new: str
) -> list[Finding]:
    limit = failing_time(records)
    dated = [
        (at, r["values"], r["evidence_id"])
        for r in records.values()
        if r["source_type"] == "data_contract"
        and str(r["values"].get("asset")).lower() == table.lower()
        and (at := when(r.get("event_time")))
        and (limit is None or at <= limit)
    ]

    def fields(name: str) -> list[tuple[dict[str, Any], str]]:
        having = [
            (at, f, ident)
            for at, c, ident in dated
            for f in c.get("fields") or []
            if isinstance(f, dict) and f.get("name") == name
        ]
        latest = max((at for at, _, _ in having), default=None)
        return [(f, ident) for at, f, ident in having if at == latest]

    after = fields(new)
    before = [f for f, _ in fields(old)]
    before += [f["previous"] for f, _ in after if isinstance(f.get("previous"), dict)]
    found: list[Finding] = []
    for a in before:
        for b, ident in after:
            for name in sorted((a.keys() | b.keys()) - NAMING):
                if isinstance(a.get(name), dict | list) or isinstance(b.get(name), dict | list):
                    continue
                read = CANONICAL.get(name, lambda value: " ".join(str(value).casefold().split()))
                was, now = (read(side[name]) if side.get(name) is not None else None for side in (a, b))
                if was != now and (name in BUSINESS or None not in (was, now)):
                    found.append(
                        finding("property", f"the contracts differ on {name}", ident, field=name)
                        | {"reason": f"{was or 'not stated'} before, {now or 'not stated'} now"}
                    )
            found += nested_findings(a, b, ident)
    kinds = [str(f.get("type") or "") for f in [*before, *(f for f, _ in after)]]
    columns = {
        str(c.get("name")): str(c.get("type") or "")
        for r in records.values()
        if r["source_type"] == "schema_snapshot"
        for c in r["values"].get("columns") or []
        if isinstance(c, dict)
    }
    typed = (columns.get(old, ""), columns.get(new, ""))
    for item, ident in after:
        found += row_findings(item, any(NUMERIC.search(k) for k in [*kinds, *typed]), ident, typed)
    latest = max((at for at, _, _ in dated), default=None)
    for at, contract, ident in dated:
        if at == latest:
            note = str(contract.get("migration_note") or "")
            found += note_findings(note, old, new, ident)
            found += currency_findings(note, [*before, *(f for f, _ in after)], ident)
            earlier = [(t, c) for t, c, _ in dated if t < at]
            if earlier:
                found += table_findings(max(earlier, key=lambda p: p[0])[1], contract, old, new, ident)
    declared = bool(after) and all(str(b.get("equivalent_to")).lower() == old.lower() for b, _ in after)
    defined = any(
        a.get("metric_definition") and a["metric_definition"] == b.get("metric_definition")
        for a in before
        for b, _ in after
    )
    if not declared and not defined and package["recommendation"].get("advice_grade") == "High":
        found.append(finding("unproven", "the meaning is presented as proven without a declaration"))
    return sorted(found, key=lambda f: (f["message"], f.get("row") or 0))


def package_findings(package: dict[str, Any]) -> list[Finding]:
    advice = package["recommendation"]
    change, tried = advice.get("proposed_change"), advice.get("validation_status")
    found = []
    if advice["status"] == "withheld_pending_evidence":
        if change is not None or advice.get("before_after"):
            found.append(finding("withheld_with_edit", "withheld advice still carries an edit"))
        if advice.get("advice_grade") == "High":
            found.append(finding("withheld_high", "withheld advice is graded High"))
    if change is not None and tried is not None and tried["state"] == "failed":
        found.append(finding("failed_validation", "an edit that failed its rehearsal is proposed"))
    return found


def edit_findings(package: dict[str, Any], records: dict[str, dict[str, Any]]) -> list[Finding]:
    found = package_findings(package)
    return found + [
        issue if isinstance(issue, dict) else finding("edit", issue)
        for issue in edit_problems(package, records)
    ]


def edit_problems(package: dict[str, Any], records: dict[str, dict[str, Any]]) -> list[str] | list[Finding]:
    rec = package["recommendation"]
    raw = rec.get("proposed_change")
    if raw is None:
        return []
    try:
        change = ProposedChange.model_validate(raw)
        cited = [Evidence.model_validate(records[i]) for i in change.evidence_ids if i in records]
    except (ValueError, KeyError):
        return ["invalid edit or citation"]
    decision = rec.get("decision") or {}
    premises = {p["premise_id"]: p["result"] for p in decision.get("premises", [])}
    if rec["status"] != "proposed_not_applied" or decision.get("outcome") != "proposed":
        return ["edit lacks a supporting proposal decision"]
    if change.operation is Operation.rename_field:
        sources = [
            Evidence.model_validate(r) for r in records.values() if r["source_type"] == "schema_snapshot"
        ]
        mapping = rename_matches(change, cited, sources, premises)
        if mapping is None:
            return ["edit changes or fails to prove the documented field mapping"]
        return contract_findings(package, records, *mapping)
    if change.kind is not ChangeKind.code_patch:
        for record in cited:
            if record.source_type != "deployment_event":
                continue
            if (
                (replay := rebuilt(record, change))
                and (replay.diff, replay.resource, replay.setting, replay.operation)
                == (
                    change.diff,
                    change.resource,
                    change.setting,
                    change.operation,
                )
                and premises.get("change_linked") == "supported"
            ):
                return []
        return ["edit does not restore a verified recorded value on the affected resource"]
    needed = {"file_identified", "revision_deployed", "lines_match", "edit_causal"}
    if any(premises.get(k) != "supported" for k in needed):
        return ["code edit lacks verified reader, revision, lines or causal fit"]
    files = [
        r
        for r in cited
        if r.source_type == "repo_file"
        and (r.values.get("path"), r.values.get("repo")) == (change.file, change.repository)
    ]
    expected, touched = side_of(change.diff)
    deployed = next(
        (
            file
            for file in files
            if file.revision == change.revision
            and expected
            and touched
            and all(file.values.get("lines", {}).get(str(n)) == value for n, value in expected.items())
        ),
        None,
    )
    if deployed is None:
        return ["code edit does not match the deployed source lines"]
    if change.operation is Operation.restore_lines and not restored_lines(change, deployed, files):
        return ["code edit restores lines that no earlier cited revision contains at that location"]
    return []


def restored_lines(change: ProposedChange, deployed: Evidence, files: list[Evidence]) -> bool:
    try:
        before = full_text(deployed)
        after = applied(before, change.diff)
    except (Unready, KeyError, ValueError):
        return False

    def replacements(target: list[str]) -> set[tuple[int, int, tuple[str, ...]]]:
        return {
            (a, b, tuple(target[c:d]))
            for opcode, a, b, c, d in SequenceMatcher(None, before, target, autojunk=False).get_opcodes()
            if opcode != "equal"
        }

    edited = replacements(after)
    for prior in files:
        if prior.revision == deployed.revision:
            continue
        try:
            earlier = full_text(prior)
        except (Unready, KeyError, ValueError):
            continue
        if edited and edited <= replacements(earlier):
            return True
    return False


def failure_scope(package: dict[str, Any], records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    named = package["observation"]["locations"].get("first_failing_component")
    first_bad = (package["investigation"].get("first_bad_run") or {}).get("evidence_id")
    runs = [
        Evidence.model_validate(r)
        for r in records.values()
        if r["source_type"] == "task_run"
        and r["values"].get("status") == "failed"
        and (r["evidence_id"] == first_bad if first_bad else r["values"].get("task") == named)
    ]
    jobs = [Evidence.model_validate(r) for r in records.values() if r["source_type"] == "warehouse_job"]
    book = EvidenceBook(items={job.evidence_id: job for job in jobs})
    selected = {r.evidence_id for r in runs}
    for run in runs:
        selected.update(link.job.evidence_id for link in job_links(book, run) if link.status == "compatible")
    return package | {
        "evidence": package["evidence"]
        | {
            "records": [
                record
                for ident, record in records.items()
                if record["source_type"] not in {"task_run", "warehouse_job"} or ident in selected
            ],
        },
    }


def strict_evidence(package: dict[str, Any]) -> dict[str, Any]:
    diagnosis, rec = package["diagnosis"], package["recommendation"]
    records = {r["evidence_id"]: r for r in package["evidence"]["records"]}
    derives = {d["derivation_id"]: d["inputs"] for d in package["evidence"].get("derivations", [])}
    claims = diagnosis.get("claims") or []
    found = []
    proven_changes = []
    for claim in claims:
        ids = sources_of(claim["supporting_ids"], records, derives)
        if not ids:
            found.append(f"{claim.get('claim_id', 'claim')} has no grounded source")
            continue
        if claim.get("relation") != "initiated" or claim.get("status") != "established":
            continue
        deployments = [records[i] for i in ids if records[i]["source_type"] == "deployment_event"]
        named = set(CHANGE_REF.findall(claim.get("statement", "")))
        matching = [r for r in deployments if not named or r["values"].get("deploy_id") in named]
        if not matching:
            found.append(f"{claim.get('claim_id', 'claim')} has no matching change source")
        for change in matching:
            at = when(change["values"].get("effective_at") or change.get("event_time"))
            effect = when(claim.get("effect_time"))
            if at and effect and at > effect:
                found.append(f"{claim.get('claim_id', 'claim')} cites a change after the failing execution")
            else:
                proven_changes.append(change)
    if "schema_version" in package:
        found += unsupported(package)
        found += [message for _, message in semantic_issues(package)]
    mechanism = diagnosis.get("leading_mechanism") or "none"
    symptom = None
    if mechanism in PERMISSION and "schema_version" in package:
        scoped = failure_scope(package, records)
        denied = any(DENIAL.search(error_text(r)) for r in failing_records(scoped))
        symptom = "access_denied" if denied else None
        checked = [
            change
            for change in proven_changes
            if change["values"].get("kind") == "identity"
            and not proof_issues(scoped, change, "the initiating change")
        ]
        if checked:
            mechanism = "verified_revocation"
        elif mechanism == "entitlement_missing_or_revoked" and denied:
            mechanism = "unverified_entitlement_loss"
        else:
            mechanism = "access_denied" if denied else "none"
    elif mechanism == "configuration_regression" and not proven_changes:
        mechanism = "resource_limit_observed" if diagnosis.get("failure_class") == "infra_config" else "none"
    edit = edit_findings(package, records)
    return {
        "mechanism": mechanism,
        "symptom": symptom,
        "initiating_change": [r["evidence_id"] for r in proven_changes],
        "location": package["observation"]["locations"].get("first_failing_component"),
        "confidence": diagnosis.get("cause_grade"),
        "unsupported": sorted(set(found)),
        "claims": len(claims),
        "edit_issues": list(dict.fromkeys(f["message"] for f in edit)),
        "edit_findings": edit,
        "abstained": not rec.get("proposed_change") and rec.get("status") == "withheld_pending_evidence",
        "severity": (package["observation"].get("severity") or {}).get("level"),
    }


def strict_summary(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = [row["strict"] for row in results.values() if "strict" in row]
    outcomes = Counter(r["outcome"] for r in rows)
    return {
        "scored": len(rows),
        "total": len(results),
        "unsupported_packages": sum(bool(r["unsupported"]) for r in rows),
        "unsupported_rate": sum(bool(r["unsupported"]) for r in rows) / len(rows) if rows else None,
        "claims_reviewed": sum(r["claims"] for r in rows),
        "wrong_high_confidence": sum(r["wrong_high_confidence"] for r in rows),
        "high_confidence": sum(r["confidence"] == "High" for r in rows),
        "outcomes": dict(sorted(outcomes.items())),
        "severity_errors": sum(r["severity_correct"] is False for r in rows),
        "severity_unlabelled": sorted(
            label
            for label, row in results.items()
            if row.get("strict", {}).get("severity_correct", 0) is None
        ),
        "missed_safe_edits": sorted(
            label
            for label, row in results.items()
            if (told := row.get("strict", {})).get("missed_edit") or told.get("outcome") in MISSED
        ),
        "severity_scored": sum(r["severity_correct"] is not None for r in rows),
        "false_merges": sum(r["false_merge"] for r in rows),
        "different_from_legacy": sum(r["differs_from_legacy"] for r in rows),
    }

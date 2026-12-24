import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from tracer.domain.base import Severity


@dataclass(frozen=True)
class ImpactAsset:
    name: str
    criticality: str
    confirmed: bool
    missed_deadline: bool = False
    incorrect_data: bool = False
    production: bool = True
    workaround: bool = False
    deadline_pending: bool = False
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Factor:
    name: str
    finding: str
    raises: bool = False
    recorded: bool = True
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class SeverityAssessment:
    level: Severity
    rule: str
    provisional: bool = False
    elements: list[dict[str, object]] = field(default_factory=list)
    missing_policy_data: list[str] = field(default_factory=list)


CRITICALITY_WORDS = {
    "critical": {
        "critical",
        "high",
        "highest",
        "p0",
        "p1",
        "tier0",
        "tier1",
        "sev0",
        "sev1",
        "gold",
        "0",
        "1",
    },
    "standard": {
        "standard",
        "medium",
        "normal",
        "moderate",
        "p2",
        "p3",
        "tier2",
        "sev2",
        "sev3",
        "silver",
        "2",
    },
    "noncritical": {
        "noncritical",
        "low",
        "lowest",
        "minor",
        "p4",
        "p5",
        "tier3",
        "tier4",
        "bronze",
        "3",
        "4",
    },
}
STATED = {
    Severity.s1: {"critical", "blocker", "p0", "p1", "sev0", "sev1", "s1", "emergency"},
    Severity.s2: {"high", "major", "p2", "sev2", "s2", "error"},
    Severity.s3: {"medium", "moderate", "normal", "warning", "warn", "p3", "sev3", "s3"},
    Severity.s4: {"low", "minor", "info", "p4", "p5", "sev4", "sev5", "s4"},
}


def compact(word: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(word or "").lower())


def criticality_of(raw: object) -> str:
    word = compact(raw)
    if word in {"", "unknown", "none"}:
        return "unknown"
    return next((level for level, words in CRITICALITY_WORDS.items() if word in words), "unknown")


def stated_severity(raw: object) -> Severity | None:
    word = compact(raw)
    return next((level for level, words in STATED.items() if word in words), None)


def element(asset: ImpactAsset) -> dict[str, object]:
    return {
        "asset": asset.name,
        "criticality": asset.criticality,
        "confirmed": asset.confirmed,
        "missed_deadline": asset.missed_deadline,
        "incorrect_data": asset.incorrect_data,
        "evidence_ids": list(asset.evidence_ids),
    }


def assess_severity(
    false_alarm: bool,
    impacted: list[ImpactAsset],
    override: Severity | None = None,
    alerting_criticality: str = "unknown",
    stated: Severity | None = None,
    factors: Sequence[Factor] = (),
    recovered: bool = False,
) -> SeverityAssessment:
    found = from_impact(false_alarm, impacted, override, alerting_criticality)
    if found.level is not Severity.unassessed:
        return found
    if stated is not None:
        level, rule = (
            stated,
            "the level the alert states, provisional because no record confirms the business impact",
        )
    elif factors:
        level, rule = from_operation(factors, recovered)
    else:
        return found
    return SeverityAssessment(level, rule, True, found.elements, found.missing_policy_data)


def from_operation(factors: Sequence[Factor], recovered: bool) -> tuple[Severity, str]:
    raised = [f.name.lower() for f in factors if f.raises]
    level = Severity.s2 if len(raised) >= 2 else Severity.s3
    if recovered:
        level = Severity.s3 if level is Severity.s2 else Severity.s4
    why = (
        f"raised by {' and '.join(raised)}" if raised else "a verified failure with no wider effect recorded"
    )
    after = ", lowered because it has recovered" if recovered else ""
    return level, f"provisional, no criticality is recorded: {why}{after}"


def from_impact(
    false_alarm: bool,
    impacted: list[ImpactAsset],
    override: Severity | None,
    alerting_criticality: str,
) -> SeverityAssessment:
    if false_alarm:
        return SeverityAssessment(Severity.none, "false alarm: no incident severity")
    elements = [element(a) for a in impacted]
    if override is not None:
        return SeverityAssessment(override, "business-supplied severity rule", elements=elements)
    confirmed = [a for a in impacted if a.confirmed]
    production = [a for a in confirmed if a.production]
    missing = sorted({f"criticality of {a.name}" for a in impacted if a.criticality == "unknown"})
    if alerting_criticality == "unknown" and not impacted:
        missing.append("criticality of alerting asset")
    critical = [a for a in confirmed if a.criticality == "critical"]
    if any(a.incorrect_data for a in critical):
        return SeverityAssessment(
            Severity.s1, "confirmed incorrect data reaches a critical decision process", elements=elements
        )
    missed = [a for a in critical if a.missed_deadline]
    if len([a for a in missed if not a.workaround]) >= 2:
        return SeverityAssessment(
            Severity.s1,
            "multiple critical services miss a binding deadline without a workaround",
            elements=elements,
        )
    if missed:
        return SeverityAssessment(Severity.s2, "a critical consumer misses its deadline", elements=elements)
    if len(production) >= 2 and any(not a.workaround for a in production):
        return SeverityAssessment(
            Severity.s2, "confirmed material failure affects several production consumers", elements=elements
        )
    if not confirmed and not impacted and alerting_criticality == "unknown":
        return SeverityAssessment(
            Severity.unassessed,
            "criticality and impact cannot be established",
            elements=elements,
            missing_policy_data=missing,
        )
    if missing and not critical and confirmed and all(a.criticality == "unknown" for a in confirmed):
        return SeverityAssessment(
            Severity.unassessed,
            "criticality cannot be established",
            elements=elements,
            missing_policy_data=missing,
        )
    if production and any(a.criticality in {"critical", "standard"} for a in production):
        return SeverityAssessment(
            Severity.s3,
            "verified production failure that is contained or has a workaround",
            elements=elements,
            missing_policy_data=missing,
        )
    if any(a.deadline_pending and a.criticality == "critical" for a in impacted):
        return SeverityAssessment(
            Severity.s3,
            "verified failure threatens a deadline that has not yet passed",
            elements=elements,
            missing_policy_data=missing,
        )
    if confirmed and all(a.criticality == "noncritical" for a in confirmed):
        return SeverityAssessment(
            Severity.s4,
            "verified noncritical incident with little demonstrated downstream impact",
            elements=elements,
            missing_policy_data=missing,
        )
    if confirmed:
        return SeverityAssessment(
            Severity.s3,
            "verified failure with limited demonstrated impact",
            elements=elements,
            missing_policy_data=missing,
        )
    return SeverityAssessment(
        Severity.unassessed, "impact cannot be established", elements=elements, missing_policy_data=missing
    )

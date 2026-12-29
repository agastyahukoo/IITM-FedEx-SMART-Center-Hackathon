import json
import re
from typing import Any

from tracer.domain.reasoning import Recommendation
from tracer.model.schemas import AdviserOutput

TOKEN = re.compile(r"[A-Za-z0-9][\w.:/@-]*[A-Za-z0-9]")
ADD = re.compile(r"\b(restore|reinstate|grant|add|raise|increase|enable|widen|set .{0,60}back to)\b", re.I)
REMOVE = re.compile(r"\b(remove|revoke|drop|lower|decrease|reduce|disable|delete|narrow)\b", re.I)
PRIVILEGE = re.compile(
    r"\b(roles/(owner|editor|admin)\w*|owner role|editor role|admin(istrator)? (role|access|rights)"
    r"|superuser|full access|all permissions|project-wide|organi[sz]ation-wide)\b",
    re.I,
)
NO_CHANGE = re.compile(r"\b(nothing (is|was) changed|no rollback|not needed|nothing to roll back)\b", re.I)
APPLIED = re.compile(r"\b(has been|was|were|have been) (applied|deployed|fixed|restored|granted)\b", re.I)


def identifiers(text: str) -> set[str]:
    return {
        t.lower()
        for t in TOKEN.findall(text)
        if (re.search(r"[_./\d]", t) or t.count("-") >= 2) and len(t) > 3 and not re.fullmatch(r"[\d.]+", t)
    }


def target_names(rec: Recommendation) -> set[str]:
    if isinstance(rec.target, dict):
        return {str(v).lower() for k, v in rec.target.items() if k in {"file", "revision"}}
    return {rec.target.lower()} if rec.target and rec.target != "unknown" else set()


def direction(text: str) -> set[str]:
    return {name for name, pattern in (("add", ADD), ("remove", REMOVE)) if pattern.search(text)}


def draft_text(rec: Recommendation) -> str:
    return " ".join(
        [
            rec.description,
            rec.before_after or "",
            rec.rollback,
            rec.scope,
            json.dumps(rec.target),
            *rec.risks,
            *rec.validation,
            *rec.prerequisites,
            *rec.assumptions,
        ]
    )


def advice_conflicts(
    rec: Recommendation, proposal: AdviserOutput, components: set[str], cited: list[dict[str, Any]]
) -> list[str]:
    draft = draft_text(rec)
    allowed = identifiers(draft) | identifiers(json.dumps(cited, default=str))
    added = " ".join(
        [
            proposal.description,
            proposal.before_after or "",
            proposal.rollback,
            *proposal.risks,
            *proposal.validation,
            *proposal.prerequisites,
            *proposal.assumptions,
        ]
    )
    problems = []
    stated = proposal.response_type
    if rec.response_type is None or stated not in (None, rec.response_type.value):
        problems.append(f"proposes {proposal.response_type}, not the verified response type")
    targets = target_names(rec)
    named = (proposal.target or "").lower()
    if targets and named and not any(t in named or named in t for t in targets):
        problems.append("names a target that is not the verified target")
    if proposal.before_after and proposal.before_after.strip() != (rec.before_after or "").strip():
        problems.append("changes the verified before and after text")
    lowered_draft = draft.lower()
    for name in sorted(components):
        if re.search(rf"\b{re.escape(name.lower())}\b", added.lower()) and name.lower() not in lowered_draft:
            problems.append(f"names {name}, which the verified advice does not concern")
    invented = sorted(identifiers(added) - allowed - {c.lower() for c in components})
    if invented:
        count = f"{len(invented)} identifiers" if len(invented) > 1 else "an identifier"
        problems.append(f"names {count} that no cited evidence or verified field contains")
    missing = sorted(identifiers(rec.description) - identifiers(proposal.description))
    if missing and proposal.description:
        problems.append(f"drops {', '.join(missing[:4])} from the verified action")
    intended, worded = direction(rec.description), direction(proposal.description)
    if intended and worded and not intended & worded:
        problems.append("states the opposite action to the verified advice")
    if any(PRIVILEGE.search(t) and not PRIVILEGE.search(draft) for t in (added,)):
        problems.append("asks for broader privilege than the verified advice")
    if APPLIED.search(added):
        problems.append("says a change was applied; advice is proposed and unapplied")
    if not proposal.rollback.strip():
        return problems
    if rec.rollback and NO_CHANGE.search(proposal.rollback) and not NO_CHANGE.search(rec.rollback):
        problems.append("rollback says nothing changes although the advice changes something")
    undo = direction(proposal.rollback)
    if intended and undo and intended <= undo and not (undo - intended):
        problems.append("rollback repeats the change instead of undoing it")
    copied = " ".join(proposal.rollback.split()) == " ".join(rec.rollback.split())
    if (
        not copied
        and (targets | identifiers(rec.rollback))
        and not identifiers(proposal.rollback) & (identifiers(rec.rollback) | identifiers(rec.description))
    ):
        problems.append("rollback does not name what the verified advice changes")
    return problems

import re
from dataclasses import dataclass, field
from typing import Any

COMMON_TEXT = """
about after again against because been before being broke cause caused could error failed failing failure
fixed from have into issue made missing moved note over pipeline problem restart restarted same service
still stopped table task that their then there this turned until updated were when which while with without
"""
COMMON = frozenset(COMMON_TEXT.split())
LIMIT = 3


@dataclass(frozen=True)
class PastIncident:
    incident_id: str
    summary: str
    failure_class: str | None
    closed_at: str | None
    source: str
    evidence_id: str | None = None
    names: tuple[str, ...] = ()


@dataclass
class Similarity:
    score: int = 0
    reasons: list[str] = field(default_factory=list)


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", text.lower().replace("_", " ")) if w not in COMMON}


def compare(past: PastIncident, names: dict[str, str], failure_class: str | None, error: str) -> Similarity:
    found = Similarity()
    text = f"{past.summary} {' '.join(past.names)}".lower()
    for name, label in names.items():
        if name and re.search(rf"(?<![\w-]){re.escape(name.lower())}(?![\w-])", text):
            found.score += 3
            found.reasons.append(f"same {label} {name}")
    if failure_class and past.failure_class == failure_class:
        found.score += 2
        found.reasons.append(f"same failure class {failure_class}")
    named = set().union(*(words(n) for n in names)) if names else set()
    shared = sorted((words(past.summary) & words(error)) - named)
    if shared:
        found.score += min(len(shared), 3)
        found.reasons.append(f"similar wording ({', '.join(shared[:3])})")
    return found


def rank(
    incidents: list[PastIncident], names: dict[str, str], failure_class: str | None, error: str
) -> list[dict[str, Any]]:
    scored = [(compare(p, names, failure_class, error), p) for p in incidents]

    kept = [(s, p) for s, p in scored if s.score >= (3 if p.failure_class else 2)]
    kept.sort(key=lambda item: item[1].closed_at or "", reverse=True)
    kept.sort(key=lambda item: item[0].score, reverse=True)
    return [
        {
            "incident_id": p.incident_id,
            "summary": p.summary,
            "failure_class": p.failure_class,
            "closed_at": p.closed_at,
            "source": p.source,
            "evidence_id": p.evidence_id,
            "similarity": s.reasons,
        }
        for s, p in kept[:LIMIT]
    ]

from dataclasses import dataclass
from datetime import datetime

CHANGE_KINDS = frozenset({"deployment", "schema_change", "config_change", "contract_change"})


@dataclass(frozen=True)
class Moment:
    time: datetime
    label: str
    kind: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class TimelineItem:
    time: datetime
    label: str
    kind: str
    evidence_ids: tuple[str, ...]
    after_first_failure: bool
    tied_with_failure: bool


def build_timeline(moments: list[Moment], first_failure: datetime | None) -> list[TimelineItem]:
    ordered = sorted(moments, key=lambda m: (m.time, m.kind, m.label, m.evidence_ids))
    items = []
    for moment in ordered:
        after = first_failure is not None and moment.kind in CHANGE_KINDS and moment.time > first_failure
        tied = first_failure is not None and moment.kind in CHANGE_KINDS and moment.time == first_failure
        items.append(TimelineItem(moment.time, moment.label, moment.kind, moment.evidence_ids, after, tied))
    return items


def eligible_initiating_changes(
    timeline: list[TimelineItem], first_failure: datetime | None
) -> list[TimelineItem]:
    return [
        i
        for i in timeline
        if i.kind in CHANGE_KINDS
        and not i.after_first_failure
        and (first_failure is None or i.time <= first_failure)
    ]

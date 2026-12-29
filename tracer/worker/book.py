import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, text

from tracer.db.records import row_to_evidence
from tracer.domain.cases import HandleView
from tracer.domain.evidence import Derivation, Evidence

EXCLUSION = re.compile(r"scope excluded (\d+) record\(s\): (.+)")


@dataclass
class EvidenceBook:
    items: dict[str, Evidence] = field(default_factory=dict)
    handles: dict[str, HandleView] = field(default_factory=dict)
    derivations: dict[str, Derivation] = field(default_factory=dict)
    excluded: dict[tuple[str, str], int] = field(default_factory=dict)

    def note_exclusions(self, capability: str, notes: list[str]) -> None:
        for note in notes:
            if found := EXCLUSION.fullmatch(note):
                key = (capability, found[2])
                self.excluded[key] = max(int(found[1]), self.excluded.get(key, 0))

    def left_out(self, capability: str) -> str | None:
        told = [
            f"{count} {'names' if count == 1 else 'name'} no {reason.split()[0]} in a source that mixes them"
            if reason.endswith("in a mixed source")
            else f"{count} {'belongs' if count == 1 else 'belong'} to another {reason.split()[0]}"
            if "differs" in reason
            else f"{count} {'has' if count == 1 else 'have'} a scope that could not be verified"
            for (name, reason), count in sorted(self.excluded.items())
            if name == capability
        ]
        return ", ".join(told) or None

    def add(self, evidence: Evidence) -> None:
        self.items[evidence.evidence_id] = evidence

    def add_handle(self, view: HandleView) -> None:
        self.handles[view.handle] = view

    def name_of(self, evidence: Evidence) -> str | None:
        view = self.handles.get(evidence.resource_handle or "")
        return view.display_name if view else None

    def handle_by_name(self, name: str, resource_type: str | None = None) -> HandleView | None:
        for view in self.handles.values():
            if view.display_name == name and (resource_type is None or view.resource_type == resource_type):
                return view
        return None

    def handles_of_type(self, resource_type: str) -> list[HandleView]:
        return sorted(
            (h for h in self.handles.values() if h.resource_type == resource_type),
            key=lambda h: h.display_name,
        )

    def of_type(self, source_type: str, about: str | None = None) -> list[Evidence]:
        found = [e for e in self.items.values() if e.source_type == source_type]
        if about is not None:
            found = [e for e in found if self.name_of(e) == about or about in map(str, e.values.values())]
        return sorted(found, key=lambda e: (e.event_time is None, e.event_time, e.evidence_id))

    def where(self, source_type: str, **match: Any) -> list[Evidence]:
        return [e for e in self.of_type(source_type) if all(e.values.get(k) == v for k, v in match.items())]

    def ids(self, evidence: Iterable[Evidence]) -> list[str]:
        return sorted({e.evidence_id for e in evidence}, key=lambda i: int(i[1:]))

    def load(self, engine: Engine, incident_id: str, run_id: str) -> None:
        key = {"i": incident_id, "r": run_id}
        with engine.connect() as connection:
            for row in connection.execute(
                text(
                    "select e.*, r.run_id as read_run, r.attempt_id as read_attempt, r.resource_handle as read_handle,"
                    " r.retrieval_time as read_time from evidence e join evidence_reads r"
                    " on r.incident_id = e.incident_id and r.evidence_id = e.evidence_id"
                    " where e.incident_id = :i and r.run_id = :r order by e.evidence_no"
                ),
                key,
            ).mappings():
                own = {
                    "run_id": row["read_run"],
                    "retrieved_by_attempt": row["read_attempt"],
                    "resource_handle": row["read_handle"],
                    "retrieval_time": row["read_time"],
                }
                self.add(row_to_evidence({**row, **own}))
            for handle_row in connection.execute(
                text(
                    "select handle, resource_type, display_name, discovered_in from resource_handles"
                    " where incident_id = :i and snapshot in (select h.snapshot from evidence_reads r"
                    " join resource_handles h on h.handle = r.resource_handle where r.run_id = :r) order by handle"
                ),
                key,
            ):
                self.add_handle(
                    HandleView(
                        handle=handle_row[0],
                        resource_type=handle_row[1],
                        display_name=handle_row[2],
                        discovered_in=handle_row[3],
                    )
                )
            for d in connection.execute(
                text("select * from derivations where incident_id = :i and run_id = :r"), key
            ).mappings():
                self.derivations[d["derivation_id"]] = Derivation(
                    derivation_id=d["derivation_id"],
                    incident_id=d["incident_id"],
                    kind=d["kind"],
                    inputs=d["inputs"],
                    method=d["method"],
                    parameters=d["parameters"],
                    result=d["result"],
                )


def reads_of(engine: Engine, run_id: str) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "select a.capability, h.display_name, a.outcome from attempts a"
                " join resource_handles h on h.handle = a.resource_handle where a.outcome <> 'unused' and a.run_id = :r"
                " order by a.created_at, a.attempt_id"
            ),
            {"r": run_id},
        ).all()
    return [{"capability": c, "resource": name, "outcome": o, "note": None} for c, name, o in rows]

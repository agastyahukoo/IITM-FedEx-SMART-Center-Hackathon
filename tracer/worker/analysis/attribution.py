from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from tracer.common.timeutil import iso, parse_ts
from tracer.domain.evidence import Evidence
from tracer.worker.analysis import facts, facts_changes
from tracer.worker.analysis.match import Dimension, State

if TYPE_CHECKING:
    from tracer.worker.analysis.facts import FactContext, FactResult

ENVIRONMENTS = {
    "production": {"production", "prod", "prd", "live"},
    "staging": {"staging", "stage", "stg", "preprod", "pre-production", "uat"},
    "development": {"development", "dev", "sandbox"},
    "test": {"test", "testing", "qa", "ci"},
}

OTHER_KINDS = {"config", "infrastructure", "identity", "runtime", "dependency"}


def environment_name(value: object) -> str | None:
    said = str(value or "").strip().lower()
    if said in {"", "unknown", "none"}:
        return None
    return next((name for name, words in ENVIRONMENTS.items() if said in words), said)


def environment_dimension(fc: "FactContext", change: Evidence) -> Dimension:
    made, seen = environment_name(change.values.get("environment")), environment_name(fc.state.environment)
    if made is None or seen is None:
        return Dimension("environment", "unknown", "the change record does not name its environment")
    if made == seen:
        return Dimension("environment", "compatible", f"the change was made in {made}")
    return Dimension(
        "environment", "contradicted", f"the change was made in {made}, the failure is in {seen}"
    )


def elsewhere(fc: "FactContext", change: Evidence) -> bool:
    return environment_dimension(fc, change).state == "contradicted"


@dataclass(frozen=True)
class Batches:
    current: Evidence | None
    previous: Evidence | None

    @property
    def revision(self) -> str | None:
        return (
            str(r)
            if self.current is not None and (r := self.current.values.get("producer_revision"))
            else None
        )

    @property
    def earlier_revision(self) -> str | None:
        return (
            str(r)
            if self.previous is not None and (r := self.previous.values.get("producer_revision"))
            else None
        )

    @property
    def ids(self) -> list[str]:
        return [e.evidence_id for e in (self.previous, self.current) if e is not None]


def batches_of_input(fc: "FactContext") -> Batches:
    current = facts.manifest_for_batch(fc)
    if current is None:
        return Batches(None, None)
    at, healthy = parse_ts(current.values["batch"]), fc.healthy_run()
    earlier = [
        e
        for e in fc.book.of_type("batch_manifest")
        if fc.book.name_of(e) == fc.book.name_of(current) and parse_ts(e.values["batch"]) < at
    ]
    good = str(healthy.values.get("batch") or "") if healthy is not None else ""
    of_healthy = [e for e in earlier if good and parse_ts(e.values["batch"]) == parse_ts(good)]
    previous = facts.resolve_manifests(of_healthy or earlier)
    return Batches(current, previous[0] if len(previous) == 1 else None)


@dataclass(frozen=True)
class Link:
    change: Evidence
    dimensions: tuple[Dimension, ...]

    def state(self, name: str) -> State:
        return next(d.state for d in self.dimensions if d.name == name)

    def reason(self, name: str) -> str:
        return next(d.reason for d in self.dimensions if d.name == name)

    @property
    def excluded(self) -> list[Dimension]:
        return [d for d in self.dimensions if d.state == "contradicted"]

    @property
    def tied(self) -> bool:
        return "compatible" in (self.state("revision"), self.state("content"))

    @property
    def attributable(self) -> bool:
        return not self.excluded and self.state("asset") == "compatible" and self.tied

    @property
    def name(self) -> str:
        values = self.change.values
        revision = f" revision {values['revision']}" if values.get("revision") else ""
        return f"{values.get('target')}{revision}"


def asset_dimension(fc: "FactContext", change: Evidence) -> Dimension:
    target, table = str(change.values.get("target") or ""), fc.input_name()
    if not target or table is None:
        return Dimension("asset", "unknown", "the change or the failing input is not named")
    if target == table:
        return Dimension("asset", "compatible", f"the change was made to {table} itself")
    feeding = facts.upstream_of(fc.state, table)
    if target in feeding:
        return Dimension("asset", "compatible", f"verified lineage shows that {target} feeds {table}")
    if feeding:
        known = ", ".join(feeding[:3])
        return Dimension(
            "asset", "contradicted", f"{table} is fed by {known}, and no lineage record names {target}"
        )
    return Dimension("asset", "unknown", f"no verified lineage record shows what feeds {table}")


def window_dimension(fc: "FactContext", change: Evidence, batches: Batches) -> Dimension:
    failing, healthy, at = fc.failure(), fc.healthy_run(), change.event_time
    if at is None or failing is None or failing.event_time is None:
        return Dimension("window", "unknown", "the time of the change or of the failure is not recorded")
    sealed = batches.current.values.get("sealed_at") if batches.current is not None else None
    until = min(failing.event_time, parse_ts(str(sealed))) if sealed else failing.event_time
    if healthy is not None and healthy.event_time and at < healthy.event_time:
        run = healthy.values.get("run_id")
        return Dimension("window", "contradicted", f"run {run} succeeded after the change")
    if at > until:
        what = "the failing batch was complete" if until < failing.event_time else "the failure"
        return Dimension("window", "contradicted", f"the change is recorded after {what} at {iso(until)}")
    return Dimension(
        "window", "compatible", "the change landed between the last good batch and the failing one"
    )


def revision_dimension(change: Evidence, batches: Batches) -> Dimension:
    revision = change.values.get("revision")
    if not revision or not batches.revision:
        return Dimension("revision", "unknown", "no batch record says which revision wrote the failing batch")
    if not facts_changes.same_revision(str(revision), batches.revision):
        return Dimension(
            "revision",
            "contradicted",
            f"the failing batch was written by revision {batches.revision}, not {revision}",
        )
    if facts_changes.same_revision(str(revision), batches.earlier_revision):
        return Dimension("revision", "contradicted", f"revision {revision} already wrote the last good batch")
    return Dimension("revision", "compatible", f"the failing batch carries revision {revision}")


def differing_fields(fc: "FactContext") -> set[str]:
    removed, added, _ = facts.removed_fields(fc) if facts.schema_pair(fc) else (set(), set(), [])
    found = {*removed, *added}
    if fields := facts_changes.changed_fields(fc):
        found |= {*fields[0], *fields[1]}
    if not found:
        found = {*fc.reading().names, *facts_changes.FIELD_SAID.findall(fc.error_text() or "")}
    return {n.lower() for n in found}


def content_dimension(fc: "FactContext", change: Evidence) -> Dimension:
    said = " ".join(str(change.values.get(k) or "") for k in ("summary", "setting", "files"))
    named = sorted(differing_fields(fc) & facts_changes.words_in(said))
    if named:
        return Dimension("content", "compatible", f"its record names {', '.join(named)}")
    return Dimension("content", "unknown", "its record does not name the field that differs")


def link_of(fc: "FactContext", change: Evidence, batches: Batches) -> Link:
    window, revision = window_dimension(fc, change, batches), revision_dimension(change, batches)
    if revision.state == "compatible" and window.state == "contradicted":
        window = Dimension("window", "unknown", window.reason)
    asset, environment = asset_dimension(fc, change), environment_dimension(fc, change)
    return Link(change, (asset, environment, window, revision, content_dimension(fc, change)))


def releases(fc: "FactContext") -> list[Evidence]:
    return [
        e
        for e in fc.book.of_type("deployment_event")
        if facts.change_kind(e.values) not in OTHER_KINDS
        and str(e.values.get("kind") or "").lower() != "commit"
        and str(e.values.get("target") or "") not in fc.workload()
    ]


@dataclass(frozen=True)
class Trigger:
    holds: bool | None
    ids: list[str]
    note: str
    brief: str = ""
    unconfirmed: str = ""
    late: Evidence | None = None
    changes: list[Evidence] = field(default_factory=list)


def of_same_release(link: Link, other: Link) -> bool:
    return link.change.values.get("revision") == other.change.values.get("revision")


def producer_trigger(fc: "FactContext") -> Trigger:
    current = facts.manifest_candidates(fc)
    if len({row.values.get("producer_revision") for row in current}) > 1:
        return Trigger(
            None,
            fc.book.ids(current),
            "Conflicting producer revisions for the batch. Request the authoritative manifest.",
            "the manifests disagree about the producer revision",
        )
    batches = batches_of_input(fc)
    links = [link_of(fc, c, batches) for c in releases(fc)]
    named = [link for link in links if link.attributable]
    proven = [link for link in named if link.state("revision") == "compatible"]
    if proven:
        return proven_trigger(fc, proven, links, batches)
    if named:
        ids = [*fc.book.ids([link.change for link in named]), *batches.ids]
        reason = "no batch record says which producer revision wrote the failing batch"
        if len(named) > 1:
            reason = f"{len(named)} releases fit and {reason}"
        changes = [link.change for link in named]
        return Trigger(
            True,
            ids,
            f"{named[-1].reason('content')}, and {named[-1].reason('asset')}",
            unconfirmed=reason,
            changes=changes,
        )
    return open_trigger(fc, links, batches)


def proven_trigger(fc: "FactContext", proven: list[Link], links: list[Link], batches: Batches) -> Trigger:
    link = max(proven, key=lambda p: (p.state("content") == "compatible", p.change.event_time is not None))
    changes, unconfirmed = [link.change], ""
    between = [
        other.change
        for other in links
        if other.change.values.get("target") == link.change.values.get("target")
        and other.state("window") == "compatible"
        and other.state("environment") != "contradicted"
        and not of_same_release(other, link)
        and link.change.event_time is not None
        and other.change.event_time is not None
        and other.change.event_time < link.change.event_time
    ]
    if between and link.state("content") != "compatible":
        changes += between
        unconfirmed = (
            f"{len(changes)} releases of {link.change.values.get('target')} landed between the two batches,"
            " and no record shows which of them changed the field"
        )
    ids = [*fc.book.ids(changes), *batches.ids]
    note = f"{link.reason('revision')}, and {link.reason('asset')}"
    late = batches.current if link.state("window") == "unknown" and link.change.event_time else None
    return Trigger(True, ids, note, unconfirmed=unconfirmed, late=late, changes=changes)


def open_trigger(fc: "FactContext", links: list[Link], batches: Batches) -> Trigger:
    table = fc.input_name() or "the input"
    producer = fc.roles.get("producer")
    source = producer.display_name if producer else f"the service that writes {table}"
    near = [link for link in links if link.state("asset") != "contradicted"]
    ids = fc.book.ids([link.change for link in near])
    if unlinked := [
        link for link in near if link.state("asset") == "unknown" and not link.excluded and link.tied
    ]:
        named = " and ".join(link.name for link in unlinked)
        note = (
            f"{unlinked[0].reason('revision') if unlinked[0].state('revision') == 'compatible' else unlinked[0].reason('content')},"
            f" but no verified lineage record links it to {table}; a lineage record from {named} to {table} would establish it"
        )
        return Trigger(None, ids, note, f"no verified lineage record links the release that fits to {table}")
    if wrong := [link for link in near if link.state("environment") == "contradicted"]:
        note = f"{wrong[-1].name} was recorded, but {wrong[-1].reason('environment')}"
        return Trigger(
            False,
            ids,
            f"{note}; the release record of {source} in that environment would establish it",
            f"the recorded release of {source} was made in another environment",
        )
    now, before = batches.revision, batches.earlier_revision
    if now and before and facts_changes.same_revision(now, before):
        note = f"revision {now} of {source} wrote both the last good and the failing batch, so no release of it explains the change"
        return Trigger(
            False,
            batches.ids,
            f"{note}; the change history of {table} itself would show who changed it",
            f"one revision of {source} wrote both the last good and the failing batch",
        )
    if now:
        note = f"the failing batch was written by revision {now} of {source}, and no deployment record of that revision was found"
        brief = f"no deployment record was found for the revision of {source} that wrote the failing batch"
        return Trigger(None, batches.ids, f"{note}; that record would establish it", brief)
    if candidates := [link for link in near if not link.excluded]:
        note = (
            f"{candidates[-1].name} was released in the window, but {candidates[-1].reason('revision')}"
            f" and {candidates[-1].reason('content')}"
        )
        return Trigger(
            None,
            ids,
            f"{note}; the producer revision of the failing batch of {table} would establish it",
            f"no record shows which release of {source} wrote the failing batch",
        )
    seen = (
        f"; {near[-1].name} does not fit: {near[-1].excluded[0].reason}" if near and near[-1].excluded else ""
    )
    note = f"no release of {source} between the last good batch and the failing one is recorded{seen}"
    brief = f"no release of {source} between the last good batch and the failing one is recorded"
    return Trigger(False, ids, f"{note}; the deployment history of {source} would establish it", brief)


def excluded_release(fc: "FactContext", change: Evidence) -> bool:
    return bool(link_of(fc, change, batches_of_input(fc)).excluded)


def unconfirmed(results: "dict[str, FactResult]", fact_id: str | None) -> str:
    result = results.get(fact_id or "")
    if result is None or result.holds is not True:
        return ""
    if result.detail.get("revision_unrecorded"):
        line = results.get("failing_line_changed_in_release")
        if line is None or line.holds is not True:
            return "no record says which revision the failing run used"
    return str(result.detail.get("unconfirmed") or "")

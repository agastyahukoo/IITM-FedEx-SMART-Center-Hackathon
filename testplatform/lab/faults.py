import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from testplatform.lab.platform import (
    BOOKINGS,
    DROP,
    KEYS,
    LOADS,
    PIPELINE,
    READER,
    REPO,
    SCANS,
    TRANSFORMS,
    Platform,
    stamp,
)

Apply = Callable[[Platform, datetime, str], None]
API_TASK = {SCANS: "load_scans", BOOKINGS: "load_bookings"}
SERVICES = (SCANS, BOOKINGS)
SPREADING = ("build_parcels", "build_routes")
FIELD = {SCANS: ("parcel_id", "parcel_ref"), BOOKINGS: ("weight_g", "weight_grams")}


NOTES = {
    SCANS: "{old} was renamed to {new}.",
    BOOKINGS: "{old} was renamed to {new}. Same unit (grams), same scale and null policy.",
}
UNITS = {BOOKINGS: {"type": "integer", "unit": "grams"}}
NEXT_RELEASE = {SCANS: "v3.9.0", BOOKINGS: "v5.3.0"}


@dataclass(frozen=True)
class Fault:
    name: str
    says: str
    components: tuple[str, ...]
    apply: Apply
    silent: Callable[[str], tuple[str, ...]] = field(default=lambda component: (component,))
    alarm: bool = True


def release(p: Platform, at: datetime, service: str, summary: str) -> None:
    p.releases[service] = NEXT_RELEASE[service]
    p.record_change(
        at - timedelta(minutes=9),
        target=service,
        kind="producer",
        revision=NEXT_RELEASE[service],
        summary=summary,
    )


def rename_field(p: Platform, at: datetime, service: str) -> None:
    old, new = FIELD[service]
    p.services[service].behaviour.rename[old] = new
    release(p, at, service, f"send {new} in place of {old}")
    p.add(
        "contracts.contracts",
        {
            "contract_id": f"ct-{service}-{NEXT_RELEASE[service]}",
            "asset": LOADS[API_TASK[service]][1],
            "version": NEXT_RELEASE[service],
            "effective": stamp(at - timedelta(minutes=9)),
            "fields": [
                {"name": new, "replaces": old, "nullable": False, **UNITS.get(service, {})}
                | ({"equivalent_to": old} if service in UNITS else {})
            ],
            "migration_note": NOTES[service].format(old=old, new=new),
        },
    )


def change_type(p: Platform, at: datetime, service: str) -> None:
    p.services[service].behaviour.as_text.add("weight_g")
    release(p, at, service, "show parcel weight with its unit")


def null_keys(p: Platform, at: datetime, service: str) -> None:
    p.services[service].behaviour.empty.add("customer_ref")
    release(p, at, service, "make customer_ref optional for guest bookings")


def provider_outage(p: Platform, at: datetime, service: str) -> None:
    p.services[service].behaviour.down = True
    p.add(
        "service_health.events",
        {
            "event_id": f"ph-{at:%m%d%H%M}",
            "service": service,
            "started_at": stamp(at - timedelta(minutes=6)),
            "summary": f"{service} is unavailable, the provider is investigating",
        },
    )


def expired_key(p: Platform, at: datetime, service: str) -> None:
    p.services[service].behaviour.expired_key = "hub-loader-7"


def rate_limit(p: Platform, at: datetime, service: str) -> None:
    served = p.services[service]
    served.behaviour.allowed = served.calls + 1
    p.add(
        "quota.quotas",
        {
            "service": service,
            "metric": "requests_per_day",
            "limit": served.calls + 1,
            "usage": served.calls + 1,
            "sampled_at": stamp(at - timedelta(minutes=1)),
        },
    )


def partial_feed(p: Platform, at: datetime, service: str) -> None:
    p.services[service].behaviour.pages_served = 1


def duplicate_feed(p: Platform, at: datetime, service: str) -> None:
    p.services[service].behaviour.repeat = 2


def missing_file(p: Platform, at: datetime, _: str) -> None:
    p.missing_files.add(stamp(at))


def revoke_access(p: Platform, at: datetime, table: str) -> None:
    p.grants[READER].discard(table)
    p.record_change(
        at - timedelta(minutes=14),
        target=REPO,
        kind="identity",
        identity=READER,
        permission="table.reader",
        resource=table,
        change="removed",
        summary="quarterly access review",
    )


BROKEN_LINE = {
    "build_parcels": ("  b.service_level,\n", "  b.service_tier,\n", "show the service tier"),
    "build_routes": ("  v.capacity\n", "  v.capacity_m3\n", "use volume for route capacity"),
    "publish_delivery": ("  p.service_level,\n", "  p.level_name,\n", "readable service level names"),
}


def new_revision(p: Platform, at: datetime, task: str, text: str, summary: str) -> None:
    revision = "rev-hub-42"
    p.code[task], p.revision[task] = text, revision
    p.revisions[revision] = dict(p.code)
    p.record_change(
        at - timedelta(minutes=11),
        target=task,
        kind="reader",
        repo=REPO,
        revision=revision,
        previous_revision="rev-hub-41",
        files=[f"models/{task}.sql"],
        summary=summary,
    )


def broken_query(p: Platform, at: datetime, task: str) -> None:
    old, new, summary = BROKEN_LINE[task]
    new_revision(p, at, task, p.code[task].replace(old, new, 1), summary)


def wrong_join(p: Platform, at: datetime, task: str) -> None:
    text = p.code[task]
    changed = {
        "build_parcels": text.replace("  group by parcel_id\n", "  group by parcel_id, depot\n"),
        "build_routes": text.replace("on s.route_code = v.route_code", "on true").replace(
            "group by v.route_code, v.vehicle, v.capacity",
            "group by v.route_code, v.vehicle, v.capacity, s.depot",
        ),
    }[task]
    new_revision(p, at, task, changed, "keep scans of every depot")


def lower_limit(p: Platform, at: datetime, task: str) -> None:
    p.settings.max_query_steps[task] = 5
    p.record_change(
        at - timedelta(minutes=17),
        target=task,
        kind="config",
        setting="max_query_steps",
        previous_value="5000000",
        new_value="5",
        summary="protect the warehouse from long queries",
    )


def full_storage(p: Platform, at: datetime, _: str) -> None:
    with closing(sqlite3.connect(p.database)) as db:
        used = db.execute("pragma page_count").fetchone()[0]
        free = db.execute("pragma freelist_count").fetchone()[0]
    p.settings.storage_pages = used - free + 1
    p.record_change(
        at - timedelta(minutes=25),
        target="hub-warehouse",
        kind="config",
        setting="storage_limit_pages",
        previous_value="100000",
        new_value=str(used - free + 1),
        summary="cut storage cost",
    )


def locked_table(p: Platform, at: datetime, task: str) -> None:
    began = stamp(at - timedelta(minutes=3))
    p.add(
        "pipeline_runs.runs",
        {
            "run_id": f"maint-{at:%m%d%H%M}",
            "pipeline": "hub_maintenance",
            "batch": stamp(at),
            "task": "compact_warehouse",
            "status": "running",
            "attempt": 1,
            "started_at": began,
            "environment": "production",
            "identity": "svc-hub-maintenance",
        },
    )

    def hold(running: str, batch: datetime) -> sqlite3.Connection | None:
        if running != task or batch != at:
            return None
        other = sqlite3.connect(p.database, timeout=0.05, isolation_level=None)
        other.execute("begin exclusive")
        return other

    p.locker = hold


def paused_schedule(p: Platform, at: datetime, _: str) -> None:
    p.settings.paused = True
    p.record_change(
        at - timedelta(minutes=13),
        target=PIPELINE,
        kind="config",
        setting="schedule_paused",
        previous_value="false",
        new_value="true",
        summary="pause during the network change",
    )


def glitch(p: Platform, at: datetime, service: str) -> None:
    p.services[service].behaviour.fail_first = 1


def fed(service: str) -> tuple[str, ...]:
    return (LOADS[API_TASK[service]][1], API_TASK[service], service)


def built(task: str) -> tuple[str, ...]:
    return (TRANSFORMS[task][1], task)


FAULTS = {
    f.name: f
    for f in (
        Fault("rename_field", "a service renames a field", SERVICES, rename_field),
        Fault("change_type", "a service sends text in a number field", (BOOKINGS,), change_type),
        Fault("null_keys", "a service leaves a required field empty", (BOOKINGS,), null_keys),
        Fault("provider_outage", "a service answers 503", SERVICES, provider_outage),
        Fault("expired_key", "a service refuses the API key", SERVICES, expired_key),
        Fault("rate_limit", "a service limits the requests", SERVICES, rate_limit),
        Fault("partial_feed", "a service sends one page of four", SERVICES, partial_feed, fed),
        Fault("duplicate_feed", "a service sends every row twice", SERVICES, duplicate_feed, fed),
        Fault("missing_file", "the vehicle file does not arrive", (DROP,), missing_file),
        Fault("revoke_access", "a table grant is removed", tuple(KEYS), revoke_access),
        Fault("broken_query", "a release breaks a query", tuple(TRANSFORMS), broken_query),
        Fault("wrong_join", "a release multiplies rows, no task fails", SPREADING, wrong_join, built),
        Fault("lower_limit", "a query limit is set too low", tuple(TRANSFORMS), lower_limit),
        Fault(
            "full_storage", "the storage limit is set below what is used", ("hub-warehouse",), full_storage
        ),
        Fault("locked_table", "another job locks the database", tuple(TRANSFORMS), locked_table),
        Fault(
            "paused_schedule", "the schedule is paused", (PIPELINE,), paused_schedule, lambda _: tuple(LOADS)
        ),
        Fault("glitch", "one request fails and its retry works", SERVICES, glitch, alarm=False),
    )
}

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from tracer.domain.evidence import Evidence
from tracer.worker.analysis.resources import Ref, bind

State = Literal["compatible", "contradicted", "unknown"]
REMOVAL = frozenset(
    ["removed", "revoked", "binding_removed", "deleted", "disabled", "expired", "detached"]
    + ["remove", "revoke", "delete", "disable", "expire", "detach", "unbind", "dropped", "withdrawn"]
)
ADDITION = frozenset(
    ["added", "granted", "binding_added", "created", "enabled", "attached"]
    + ["add", "grant", "create", "enable", "attach", "bind"]
)
VIEWER = frozenset({"bigquery.tables.get", "bigquery.tables.getdata", "bigquery.tables.list"})
EDITOR = VIEWER | {"bigquery.tables.updatedata", "bigquery.tables.create", "bigquery.tables.update"}
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "roles/bigquery.dataviewer": VIEWER,
    "roles/bigquery.dataeditor": EDITOR,
    "roles/bigquery.dataowner": EDITOR | {"bigquery.tables.delete", "bigquery.tables.setiampolicy"},
    "roles/bigquery.jobuser": frozenset({"bigquery.jobs.create"}),
    "roles/bigquery.user": frozenset(
        {"bigquery.jobs.create", "bigquery.datasets.get", "bigquery.tables.list"}
    ),
    "roles/storage.objectviewer": frozenset({"storage.objects.get", "storage.objects.list"}),
    "roles/storage.objectcreator": frozenset({"storage.objects.create"}),
    "roles/storage.objectadmin": frozenset(
        {"storage.objects.get", "storage.objects.list", "storage.objects.create", "storage.objects.delete"}
    ),
    "roles/pubsub.subscriber": frozenset({"pubsub.subscriptions.consume"}),
    "roles/pubsub.publisher": frozenset({"pubsub.topics.publish"}),
}
IDENTITY_FIELDS = ("identity", "service_account", "principal", "run_as")
PROOF = ("identity", "resource", "operation", "direction", "time")


@dataclass(frozen=True)
class Dimension:
    name: str
    state: State
    reason: str


@dataclass
class ChangeMatch:
    evidence_id: str
    dimensions: list[Dimension] = field(default_factory=list)

    def state(self, name: str) -> State:
        return next((d.state for d in self.dimensions if d.name == name), "unknown")

    @property
    def contradicted(self) -> list[Dimension]:
        return [d for d in self.dimensions if d.state == "contradicted"]

    @property
    def missing(self) -> list[Dimension]:
        return [d for d in self.dimensions if d.state == "unknown"]

    @property
    def missing_effect(self) -> bool:
        return any(d.name == "effect" for d in self.dimensions)

    @property
    def candidate(self) -> bool:
        return not self.contradicted

    @property
    def supports(self) -> bool:
        if self.contradicted:
            return False
        if any(d.name == "direction" for d in self.dimensions):
            return not self.missing_effect and all(self.state(name) == "compatible" for name in PROOF)
        if any(d.name == "mechanism" for d in self.dimensions):
            return self.state("mechanism") == "compatible"
        if any(d.name == "location" for d in self.dimensions):
            return self.state("time") == "compatible" and "compatible" in (
                self.state("location"),
                self.state("service"),
            )
        return "compatible" in (self.state("resource"), self.state("identity"))

    def as_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "supports": self.supports,
            "missing": [d.name for d in self.missing],
            "dimensions": {d.name: {"state": d.state, "reason": d.reason} for d in self.dimensions},
        }


def short(name: str) -> str:
    cleaned = name.strip().strip("`'\"").lower()
    return cleaned.replace(":", ".").rsplit(".", 1)[-1]


def runtime_identity(denied_identity: str | None, records: list[Evidence]) -> str | None:
    if denied_identity:
        return denied_identity
    for record in records:
        for key in IDENTITY_FIELDS:
            if isinstance(value := record.values.get(key), str) and value:
                return value
    return None


OBJECT_PATH = re.compile(r"(?i)(?:^|/)(?:buckets|topics|subscriptions|secrets|b)/([^/]+)")


def object_name(resource: str) -> str:
    text = resource.strip().strip("`'\"").lower()
    if match := OBJECT_PATH.search(text):
        return match.group(1)
    return re.sub(r"^(?:gs://|//storage\.googleapis\.com/)", "", text).split("/", 1)[0]


def resource_dimension(
    changed: str | None,
    denied: list[str],
    scope: str | None = None,
    context: tuple[Ref, ...] = (),
    objects: tuple[str, ...] = (),
) -> Dimension:
    if changed and objects:
        named, wanted = object_name(changed), {object_name(o) for o in objects}
        if named in wanted:
            return Dimension("resource", "compatible", f"the change and the denial both name {named}")
        if (scope or "").lower() not in {"project", "folder", "organization"} and "." not in named:
            return Dimension(
                "resource",
                "contradicted",
                f"the change is on {changed}; the denied resource is {', '.join(sorted(wanted))}",
            )
    binding = bind(changed, scope, denied, context)
    return Dimension("resource", binding.state, binding.reason)


VERBS = {
    "read": ("read", "select", "query", "view", "list", "fetch", "open"),
    "write": ("write", "insert", "update", "create", "append", "publish", "modify"),
    "delete": ("delete", "drop", "remove", "truncate"),
}
GRANTED_VERB = {
    "read": re.compile(r"(?i)(?:get(?:data)?|list|read(?:er)?|view(?:er)?|select|subscriber|consume)$"),
    "write": re.compile(r"(?i)(?:create|creator|update(?:data)?|insert|write(?:r)?|editor|publish(?:er)?)$"),
    "delete": re.compile(r"(?i)(?:delete|remove|drop)$"),
}
# What a role has to hold to do the same to the data itself. Listing a table or reading its columns is not enough.
ON_DATA = {
    "read": (".getdata", "objects.get", ".consume"),
    "write": (".updatedata", "objects.create", ".publish"),
    "delete": (".delete",),
}
DENIED_VERB = re.compile(
    r"(?i)(?:(?:not|no longer) (?:\w+ )?(?:allowed|permitted|authori[sz]ed|able) to|cannot|can't|may not|denied|refused|(?:permissions?|privileges?|rights?|access) to)\s+(?:to\s+)?(\w+)"
)


def denied_verb(error: str) -> str | None:
    for word in DENIED_VERB.findall(error):
        for verb, forms in VERBS.items():
            if word.lower() in forms:
                return verb
    return None


def worded_operation(changed: str, verb: str) -> Dimension:
    if (held := ROLE_PERMISSIONS.get(changed.lower())) is not None:
        if gives := next((p for p in sorted(held) if p.endswith(ON_DATA[verb])), None):
            return Dimension(
                "operation", "compatible", f"{changed} includes {gives}, which is needed to {verb}"
            )
        return Dimension("operation", "unknown", f"{changed} is not known to cover the denied {verb}")
    kinds = [name for name, pattern in GRANTED_VERB.items() if pattern.search(changed)]
    if verb in kinds:
        return Dimension("operation", "compatible", f"{changed} is the access needed to {verb}")
    return Dimension("operation", "unknown", f"whether {changed} covers the denied {verb} is not recorded")


def operation_dimension(changed: str | None, denied: str | None, verb: str | None = None) -> Dimension:
    if changed and not denied and verb:
        return worded_operation(changed, verb)
    if not changed or not denied:
        return Dimension(
            "operation", "unknown", "the changed permission or the denied operation is not named"
        )
    granted, wanted = changed.lower(), denied.lower()
    if granted.startswith("roles/"):
        service, needed = granted[6:].split(".", 1)[0], wanted.split(".", 1)[0]
        if (permissions := ROLE_PERMISSIONS.get(granted)) is not None:
            if wanted in permissions or any(p.endswith("." + wanted) for p in permissions):
                return Dimension("operation", "compatible", f"{changed} includes {denied}")
            return Dimension("operation", "contradicted", f"{changed} does not include {denied}")
        if service != needed:
            return Dimension(
                "operation",
                "contradicted",
                f"{changed} is a {service} role; {denied} is a {needed} permission",
            )
        return Dimension("operation", "unknown", f"whether {changed} includes {denied} is not recorded")
    if granted == wanted or wanted.endswith("." + granted) or granted.endswith("." + wanted):
        return Dimension(
            "operation", "compatible", f"the changed permission {changed} is the denied {denied}"
        )
    return Dimension(
        "operation", "contradicted", f"the changed permission {changed} is not the denied {denied}"
    )


def direction_dimension(change: str | None) -> Dimension:
    word = (change or "").lower()
    if word in REMOVAL:
        return Dimension("direction", "compatible", f"the entitlement was {word}")
    if word in ADDITION:
        return Dimension(
            "direction", "contradicted", f"the entitlement was {word}, which cannot cause a denial"
        )
    return Dimension("direction", "unknown", f"the direction of the change is {word or 'not recorded'}")


def principal(name: str) -> str:
    return re.sub(r"^(?:serviceaccount|user|group):", "", name.strip().lower())


def identity_dimension(changed: str | None, runtime: str | None) -> Dimension:
    if not changed or not runtime:
        return Dimension(
            "identity", "unknown", "the runtime identity of the failing operation is not named in its records"
        )
    if principal(changed) == principal(runtime):
        return Dimension("identity", "compatible", f"the failing operation ran as {runtime}")
    a, b = principal(changed), principal(runtime)
    if a.split("@")[0] == b.split("@")[0] and ("@" in a) != ("@" in b):
        return Dimension(
            "identity",
            "unknown",
            f"{changed} and {runtime} share a name, but the records do not show they are one principal",
        )
    return Dimension(
        "identity", "contradicted", f"the change is for {changed}; the failing operation ran as {runtime}"
    )


def time_dimension(changed_at: datetime | None, failed_at: datetime | None) -> Dimension:
    if changed_at is None or failed_at is None:
        return Dimension("time", "unknown", "the change time or the failure time is not recorded")
    if changed_at <= failed_at:
        return Dimension("time", "compatible", f"the change at {changed_at.isoformat()} precedes the failure")
    return Dimension("time", "contradicted", f"the change at {changed_at.isoformat()} follows the failure")


def same_binding(a: Evidence, b: Evidence, context: tuple[Ref, ...]) -> bool:
    x, y = a.values, b.values
    if (
        not x.get("identity")
        or not y.get("identity")
        or principal(str(x["identity"])) != principal(str(y["identity"]))
    ):
        return False
    if str(x.get("permission") or "").lower() != str(y.get("permission") or "").lower():
        return False
    other = y.get("resource")
    return (
        bool(other) and bind(x.get("resource"), x.get("scope"), [str(other)], context).state == "compatible"
    )


def reversal_dimension(
    change: Evidence, others: tuple[Evidence, ...], failed_at: datetime | None, context: tuple[Ref, ...]
) -> Dimension:
    if change.event_time is None or failed_at is None:
        return Dimension("reversal", "unknown", "the change time or the failure time is not recorded")
    undone = sorted(
        (
            o
            for o in others
            if o.evidence_id != change.evidence_id
            and str(o.values.get("change") or "").lower() in ADDITION
            and o.event_time is not None
            and change.event_time < o.event_time <= failed_at
            and same_binding(change, o, context)
        ),
        key=lambda o: (o.event_time, o.evidence_id),
    )
    if undone:
        first = undone[0]
        ref = first.values.get("deploy_id") or first.evidence_id
        return Dimension(
            "reversal",
            "contradicted",
            f"{ref} granted the same permission again at {first.event_time.isoformat() if first.event_time else 'an unknown time'}, before the failure",
        )
    return Dimension("reversal", "compatible", "no later record restores the entitlement before the failure")


def match_entitlement(
    change: Evidence,
    denied_resources: list[str],
    denied_operation: str | None,
    runtime: str | None,
    failed_at: datetime | None,
    context: tuple[Ref, ...] = (),
    others: tuple[Evidence, ...] = (),
    verb: str | None = None,
    objects: tuple[str, ...] = (),
) -> ChangeMatch:
    values = change.values
    return ChangeMatch(
        change.evidence_id,
        [
            identity_dimension(values.get("identity"), runtime),
            resource_dimension(
                values.get("resource"), denied_resources, values.get("scope"), context, objects
            ),
            operation_dimension(values.get("permission"), denied_operation, verb),
            direction_dimension(values.get("change")),
            time_dimension(change.event_time, failed_at),
            reversal_dimension(change, others, failed_at, context),
        ],
    )


MECHANISM_WORDS: dict[str, frozenset[str]] = {
    "resource_limit": frozenset(
        [
            "memory",
            "mem",
            "ram",
            "heap",
            "cpu",
            "cpus",
            "core",
            "cores",
            "disk",
            "storage",
            "worker",
            "workers",
            "executor",
            "executors",
            "limit",
            "limits",
            "capacity",
            "size",
            "slots",
            "xmx",
            "replicas",
            "instances",
            "pool",
            "broadcast",
            "shuffle",
            "partitions",
            "parallelism",
            "concurrency",
            "buffer",
            "cache",
            "overhead",
            "spill",
            "chunk",
            "chunksize",
            "batch",
            "fetch",
            "prefetch",
        ]
    ),
    "connection": frozenset(
        [
            "host",
            "hostname",
            "endpoint",
            "url",
            "uri",
            "dns",
            "port",
            "address",
            "proxy",
            "timeout",
            "server",
            "network",
            "tls",
            "ssl",
            "source",
            "firewall",
            "egress",
            "ingress",
            "ports",
            "hosts",
            "allowlist",
            "allowlisted",
            "vpc",
            "subnet",
            "route",
            "nat",
            "peering",
            "connector",
        ]
    ),
    "permission": frozenset(
        [
            "credential",
            "credentials",
            "password",
            "secret",
            "token",
            "key",
            "identity",
            "account",
            "role",
            "auth",
        ]
    ),
    "name": frozenset(
        ["column", "columns", "field", "fields", "schema", "mapping", "query", "table", "dialect"]
    ),
    "location": frozenset({"location", "region", "zone", "dataset", "multiregion"}),
    "time_limit": frozenset(
        ["timeout", "deadline", "duration", "seconds", "minutes", "wait", "limit", "slots", "capacity"]
        + ["interval", "poll", "batch", "records"]
        + ["reservation", "workers", "executors", "cpu", "cores", "instances", "replicas", "parallelism"]
    ),
    "quota": frozenset({"quota", "limit", "slots", "rate", "concurrency", "parallelism", "batch"}),
    "credential": frozenset(
        {"credential", "credentials", "secret", "token", "password", "key", "auth", "oauth", "rotation"}
    ),
    "certificate": frozenset({"certificate", "cert", "ca", "tls", "ssl", "truststore", "endpoint", "host"}),
    "missing_object": frozenset(
        {"bucket", "path", "uri", "url", "prefix", "table", "dataset", "source", "location", "file", "folder"}
    ),
    "lock": frozenset({"concurrency", "parallelism", "schedule", "isolation", "lock", "runs"}),
    "worker_lost": frozenset(
        {"worker", "workers", "preemptible", "spot", "heartbeat", "grace", "autoscaling", "machine", "node"}
    ),
    "value": frozenset({"locale", "timezone", "encoding", "delimiter", "charset", "parser"}),
    "query": frozenset({"dialect", "engine", "sql", "query"}),
    "rejected_request": frozenset({"endpoint", "url", "api", "version", "base", "path"}),
    "throttled": frozenset({"concurrency", "parallelism", "rate", "retries", "retry", "requests", "backoff"}),
    "unavailable": frozenset({"endpoint", "url", "host", "proxy", "retries"}),
}
COSMETIC = frozenset(
    [
        "log",
        "logs",
        "logging",
        "format",
        "timestamp",
        "rendering",
        "render",
        "color",
        "colour",
        "theme",
        "label",
        "labels",
        "description",
        "display",
        "banner",
        "verbosity",
        "locale",
    ]
)
FAILURE_WORDS = {
    "resource_limit": "exhausted memory, disk or compute",
    "connection": "a connection failure",
    "permission": "an access denial",
    "name": "a missing field or name",
    "trace": "an application exception",
    "location": "a location mismatch",
    "time_limit": "a time limit that was exceeded",
    "quota": "an exhausted quota",
    "credential": "a rejected credential",
    "certificate": "a rejected certificate",
    "missing_object": "an object that was not found",
    "lock": "a lock conflict",
    "worker_lost": "a worker that stopped",
    "value": "a value in an unexpected format",
    "type": "a type mismatch",
    "null": "a null in a required field",
    "duplicate": "a duplicate key",
    "query": "a query error",
    "rejected_request": "a request the service refused",
    "throttled": "throttled requests",
    "unavailable": "an unavailable service",
}
GLOBAL = frozenset({"global", "all", "multi-region", "worldwide", "*"})


def tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", name.lower()) if t} | set(spelled(name).split())


def spelled(text: str) -> str:
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text).lower()
    return f" {' '.join(re.findall(r'[a-z0-9]+', split))} "


def mechanism_dimension(
    setting: str | None, new_value: object, categories: frozenset[str], error: str
) -> Dimension:
    if not setting:
        return Dimension("mechanism", "unknown", "the change record does not name the setting")
    value = str(new_value) if new_value is not None else ""
    if len(value) >= 2 and value.lower() in error.lower():
        return Dimension(
            "mechanism", "compatible", f"the new value {value} of {setting} appears in the failure"
        )
    if len(tokens(setting)) > 1 and spelled(setting) in spelled(error):
        return Dimension("mechanism", "compatible", f"the failure names the setting {setting}")
    words = tokens(setting)
    related = [c for c in categories if words & MECHANISM_WORDS.get(c, frozenset())]
    if related:
        return Dimension(
            "mechanism",
            "compatible",
            f"{setting} governs what failed ({' or '.join(sorted(FAILURE_WORDS.get(c, c) for c in related))})",
        )
    if words and words <= COSMETIC:
        kinds = " or ".join(sorted(FAILURE_WORDS.get(c, c) for c in categories)) or "the observed error"
        return Dimension(
            "mechanism", "contradicted", f"{setting} only changes presentation and cannot cause {kinds}"
        )
    return Dimension("mechanism", "unknown", f"no recorded mechanism connects {setting} to the failure")


LIST = re.compile(r"[,;\s\[\]\"']+")
CLOSED = frozenset({"", "none", "null", "[]", "closed", "deny", "denied", "removed"})


def withdrawn(change: Evidence, error: str) -> str | None:
    before, after = change.values.get("previous_value"), change.values.get("new_value")
    if before is None:
        return None
    old, new = ({v for v in LIST.split(str(x or "").lower()) if v} for x in (before, after))
    if len(old) < 2 and str(after or "").strip().lower() not in CLOSED:
        return None
    text = error.lower()
    lost = [v for v in sorted(old - new, key=len, reverse=True) if len(v) >= 2 and v not in CLOSED]
    return next((v for v in lost if re.search(rf"(?<![\w.]){re.escape(v)}(?![\w]|\.\d)", text)), None)


def reach_dimension(target: str | None, workload: set[str], lost: str | None = None) -> Dimension:
    if lost:
        return Dimension("reach", "compatible", f"the change took away {lost}, which the failing work used")
    if not target:
        return Dimension("reach", "unknown", "the change record does not name its target")
    if target in workload:
        return Dimension(
            "reach", "compatible", f"the change was applied to {target}, which ran the failing work"
        )
    return Dimension("reach", "unknown", f"no record shows that {target} runs the failing work")


def match_config(
    change: Evidence, categories: frozenset[str], error: str, workload: set[str], failed_at: datetime | None
) -> ChangeMatch:
    values = change.values
    return ChangeMatch(
        change.evidence_id,
        [
            mechanism_dimension(values.get("setting"), values.get("new_value"), categories, error),
            reach_dimension(values.get("target"), workload, withdrawn(change, error)),
            time_dimension(change.event_time, failed_at),
        ],
    )


def area(region: str) -> str:
    return re.split(r"[-_ ]", region.lower())[0].replace("europe", "eu").replace("northamerica", "us")


def location_dimension(incident: str | None, run: str | None) -> Dimension:
    if incident and incident.lower() in GLOBAL:
        return Dimension("location", "compatible", f"the incident is documented as {incident}")
    if not incident or not run:
        return Dimension("location", "unknown", "the incident or the failing run does not name its region")
    a, b = incident.lower(), run.lower()
    if a == b or (area(a) == area(b) and ("-" not in a or "-" not in b)):
        return Dimension("location", "compatible", f"the incident in {incident} covers the run in {run}")
    return Dimension(
        "location", "contradicted", f"the incident is in {incident}; the failing run is in {run}"
    )


def window_dimension(
    started: datetime | None, ended: datetime | None, failed_at: datetime | None
) -> Dimension:
    if started is None or failed_at is None:
        return Dimension("time", "unknown", "the incident start or the failure time is not recorded")
    if started <= failed_at and (ended is None or ended >= failed_at):
        return Dimension("time", "compatible", "the incident was open when the run failed")
    return Dimension("time", "contradicted", "the incident was not open when the run failed")


def service_dimension(service: str | None, related: set[str]) -> Dimension:
    if not service:
        return Dimension("service", "unknown", "the incident does not name its service")
    if service in related:
        return Dimension("service", "compatible", f"{service} is used by the failing work")
    return Dimension("service", "unknown", f"no record shows that the failing work uses {service}")


def match_incident(
    incident: Evidence,
    run_region: str | None,
    related: set[str],
    ended: datetime | None,
    failed_at: datetime | None,
) -> ChangeMatch:
    values = incident.values
    return ChangeMatch(
        incident.evidence_id,
        [
            location_dimension(values.get("region"), run_region),
            window_dimension(incident.event_time, ended, failed_at),
            service_dimension(values.get("service"), related),
        ],
    )

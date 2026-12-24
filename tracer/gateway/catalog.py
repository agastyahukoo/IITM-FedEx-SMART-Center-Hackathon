from dataclasses import dataclass, field

CATALOGUE_VERSION = "1.0"
ASSET_TYPES = frozenset({"dashboard", "extract", "table", "task", "service", "pipeline"})


@dataclass(frozen=True)
class Capability:
    name: str
    description: str
    resource_types: frozenset[str]
    limit_cap: int = 50
    size_rank: int = 1
    parameters: dict[str, str] = field(default_factory=dict)


def _cap(
    name: str,
    description: str,
    types: set[str] | frozenset[str],
    cap: int = 50,
    size: int = 1,
    parameters: dict[str, str] | None = None,
) -> Capability:
    return Capability(name, description, frozenset(types), cap, size, parameters or {})


CAPABILITIES: dict[str, Capability] = {
    c.name: c
    for c in (
        _cap("alert.get", "Read alerts in the incident's alert stream.", {"alert_scope"}),
        _cap("policy.get", "Read delivery policy and maintenance windows for an asset.", ASSET_TYPES),
        _cap("asset.get", "Read catalogue entry: type, criticality, owner.", ASSET_TYPES),
        _cap("asset.list", "List the catalogue entries in the incident's scope.", {"alert_scope"}, 40, 2),
        _cap(
            "runs.list",
            "List scheduler runs and task attempts for a task or pipeline.",
            {"task", "pipeline"},
            40,
            2,
        ),
        _cap("runs.get", "Read one scheduler run by run id.", {"task", "pipeline"}, 10, 1, {"run_id": "str"}),
        _cap(
            "logs.query",
            "Read structured service logs, collapsed by template.",
            {"service", "task", "pipeline"},
            30,
            3,
        ),
        _cap(
            "metrics.query",
            "Read freshness and metric samples for an asset.",
            {"dashboard", "extract", "table", "service"},
        ),
        _cap(
            "service_health.list",
            "Read provider incidents for a service, or for the whole platform.",
            {"service", "alert_scope"},
        ),
        _cap(
            "quota.get",
            "Read quota usage for a service, or for the whole platform.",
            {"service", "alert_scope"},
        ),
        _cap("warehouse.job.get", "Read diagnostics of one existing warehouse job.", {"warehouse_job"}, 5),
        _cap("warehouse.schema.get", "Read schema snapshots of a table.", {"table"}, 10, 2),
        _cap("data.profile.get", "Read batch manifests and profiles of a table.", {"table"}, 20, 2),
        _cap(
            "lineage.list",
            "Read dependency edges and consumer schedules around an asset.",
            ASSET_TYPES,
            40,
            2,
        ),
        _cap("contract.get", "Read declared data contracts and migration notes.", {"table", "service"}, 10),
        _cap(
            "deploy.get",
            "Read change records for a service or pipeline, or for the whole platform.",
            {"service", "pipeline", "task", "alert_scope"},
            20,
        ),
        _cap(
            "repo.file_at_revision",
            "Read a repository file at a given revision.",
            {"repo_file"},
            1,
            3,
            {"line": "int"},
        ),
        _cap("repo.compare", "Compare two revisions of a repository.", {"repo_file"}, 1, 3),
        _cap("incidents.search", "Search closed historical incidents.", {"alert_scope"}, 40, 2),
    )
}

SENSITIVE_PARAMETER_KEYS = frozenset({"project", "url", "uri", "path", "host", "command", "sql", "query"})

import argparse
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, Engine, text

from tracer.common.canonical import canonical_hash
from tracer.common.settings import get_settings
from tracer.db.accounts import USERNAME, by_identity, by_username, create_federated, record_event
from tracer.db.engine import make_engine

Role = Literal["viewer", "operator", "reviewer", "owner"]


class ProjectAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,127}$")
    name: str = Field(min_length=1, max_length=160)
    members: dict[str, Role]
    intake_digest: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    intakes: dict[str, Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = {}


class OrganizationAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,127}$")
    name: str = Field(min_length=1, max_length=160)
    projects: list[ProjectAccess] = Field(min_length=1)


class FederatedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issuer: str = Field(pattern=r"^https?://[^\s]{1,500}$")
    subject: str = Field(min_length=1, max_length=255)
    role: Literal["reviewer", "admin"] = "reviewer"


class AccessMap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accounts: dict[Annotated[str, Field(pattern=USERNAME.pattern)], FederatedAccount] = {}
    organizations: list[OrganizationAccess] = Field(min_length=1)


OWNERSHIP_CONSTRAINTS = {
    "incidents": {
        "incident_project_registered": "foreign key (project_scope) references projects(project_scope)"
    },
    "signals": {
        "signal_project_registered": "foreign key (project_scope) references projects(project_scope)"
    },
    "live_projects": {"live_project_registered": "foreign key (project) references projects(project_scope)"},
    "findings": {"finding_project_registered": "foreign key (project) references projects(project_scope)"},
    "runs": {
        "run_incident_key": "unique (run_id, incident_id)",
        "parent_run_same_incident": "foreign key (parent_run_id, incident_id) references runs(run_id, incident_id)",
    },
    "packages": {
        "package_run_same_incident": "foreign key (run_id, incident_id) references runs(run_id, incident_id)"
    },
    "evidence_reads": {
        "read_run_same_incident": "foreign key (run_id, incident_id) references runs(run_id, incident_id)"
    },
    "review_events": {
        "review_package_exists": "foreign key (incident_id, revision) references packages(incident_id, revision)",
        "review_run_same_incident": "foreign key (follow_up_run_id, incident_id) references runs(run_id, incident_id)",
    },
}


def bind_accounts(connection: Connection, mapping: AccessMap) -> dict[str, str]:
    bound: dict[str, str] = {}
    for username, wanted in mapping.accounts.items():
        account = by_identity(connection, wanted.issuer, wanted.subject) or create_federated(
            connection, wanted.issuer, wanted.subject, username, "access-map"
        )
        if account.role != wanted.role:
            connection.execute(
                text("update reviewers set role = :role where reviewer_id = :r"),
                {"role": wanted.role, "r": account.reviewer_id},
            )
            connection.execute(
                text("delete from sessions where reviewer_id = :r"), {"r": account.reviewer_id}
            )
            record_event(connection, "access-map", "role_changed", account.reviewer_id, {"role": wanted.role})
        bound[username] = account.reviewer_id
    return bound


def configure(engine: Engine, mapping: AccessMap, *, apply: bool) -> dict[str, int]:
    organizations = {org.key: org.name for org in mapping.organizations}
    projects = {project.key: (org.key, project) for org in mapping.organizations for project in org.projects}
    if len(organizations) != len(mapping.organizations) or len(projects) != sum(
        len(org.projects) for org in mapping.organizations
    ):
        raise ValueError("each organization and mounted source key must appear exactly once")
    if {"unknown", "none", "null", "unspecified"} & projects.keys():
        raise ValueError("register an unambiguous source key for each project")
    errors = [key for key, (_, p) in projects.items() if "owner" not in p.members.values()]
    if errors:
        raise ValueError(f"projects without an explicit owner {sorted(errors)}")
    with engine.begin() as connection:
        connection.execute(text("select enforced from workspace_access where singleton for update"))
        connection.execute(
            text(
                "lock table incidents, signals, bundles, live_projects, findings in share row exclusive mode"
            )
        )
        recorded = set(
            connection.scalars(
                text(
                    "select project_scope from incidents union select project_scope from signals"
                    " union select meta->>'project' from bundles"
                    " union select project from live_projects union select project from findings"
                )
            )
        )
        if missing := recorded - projects.keys():
            raise ValueError(f"existing records need an explicit project mapping {sorted(map(str, missing))}")
        before: dict[str, str] = dict(
            connection.execute(text("select project_scope, organization_id from projects")).all()
        )
        if set(before) - projects.keys():
            raise ValueError("the map must include every previously registered project")
        if any(projects[key][0] != org for key, org in before.items()):
            raise ValueError(
                "moving a registered project between organizations requires a separate migration"
            )
        if connection.scalar(
            text(
                "select exists (select 1 from incident_signals x join incidents i using (incident_id)"
                " join signals s using (signal_id) where (i.project_scope, i.environment)"
                " is distinct from (s.project_scope, s.environment))"
            )
        ):
            raise ValueError("existing alert links cross project or environment")
        if connection.scalar(
            text(
                "select exists (select 1 from packages p left join runs r"
                " on r.run_id = p.run_id and r.incident_id = p.incident_id where r.run_id is null)"
            )
        ):
            raise ValueError("existing packages need a verified owning run")
        reviewers: dict[str, str] = dict(
            connection.execute(text("select username, reviewer_id from reviewers")).all()
        )
        users = {user for _, project in projects.values() for user in project.members}
        for username, account in mapping.accounts.items():
            known = by_identity(connection, account.issuer, account.subject)
            named = by_username(connection, username)
            if (known and known.username != username) or (named and named != known):
                raise ValueError(f"account {username} is already bound to a different identity")
        if unknown := users - reviewers.keys() - mapping.accounts.keys():
            raise ValueError(f"create or correct the listed accounts {sorted(unknown)}")
        intakes = {name: key for key, (_, p) in projects.items() for name in p.intakes}
        if len(intakes) != sum(len(p.intakes) for _, p in projects.values()):
            raise ValueError("each intake binding must belong to exactly one project")
        if apply:
            reviewers |= bind_accounts(connection, mapping)
            for key, name in organizations.items():
                connection.execute(
                    text(
                        "insert into organizations (organization_id, name) values (:key, :name)"
                        " on conflict (organization_id) do update set name = excluded.name"
                    ),
                    {"key": key, "name": name},
                )
            for key, (org, project) in projects.items():
                connection.execute(
                    text(
                        "insert into projects (project_scope, organization_id, name, intake_digest)"
                        " values (:p, :org, :name, :digest) on conflict (project_scope)"
                        " do update set name = excluded.name, intake_digest = excluded.intake_digest"
                    ),
                    {"p": key, "org": org, "name": project.name, "digest": project.intake_digest},
                )
                connection.execute(
                    text("delete from project_memberships where project_scope = :p"), {"p": key}
                )
                connection.execute(
                    text(
                        "insert into project_memberships (project_scope, reviewer_id, role) values (:p, :r, :role)"
                    ),
                    [
                        {"p": key, "r": reviewers[user], "role": role}
                        for user, role in project.members.items()
                    ],
                )
            connection.execute(text("delete from intake_bindings"))
            for key, (_, project) in projects.items():
                for name, digest in project.intakes.items():
                    connection.execute(
                        text(
                            "insert into intake_bindings (binding_id, project_scope, digest) values (:b, :p, :d)"
                        ),
                        {"b": name, "p": key, "d": digest},
                    )
            for table, constraints in OWNERSHIP_CONSTRAINTS.items():
                existing = set(
                    connection.scalars(
                        text("select conname from pg_constraint where conrelid = to_regclass(:table)"),
                        {"table": table},
                    )
                )
                for name, rule in constraints.items():
                    if name not in existing:
                        connection.execute(text(f"alter table {table} add constraint {name} {rule}"))
            connection.execute(
                text(
                    "insert into workspace_access_events (applied_by, ownership_digest, projects)"
                    " values (session_user, :digest, :projects)"
                ),
                {"digest": canonical_hash(mapping.model_dump(mode="json")), "projects": len(projects)},
            )
            connection.execute(text("update workspace_access set enforced = true where singleton"))
    return {"organizations": len(organizations), "projects": len(projects), "accounts": len(users)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate or apply the explicit workspace ownership map.")
    parser.add_argument("mapping", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    engine = make_engine(get_settings().db.migrator_url.get_secret_value())
    try:
        result = configure(engine, AccessMap.model_validate_json(args.mapping.read_text()), apply=args.apply)
    except ValueError as error:
        parser.error(str(error))
    finally:
        engine.dispose()
    print(json.dumps({"written": args.apply, **result}))


if __name__ == "__main__":
    main()

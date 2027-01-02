import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, text
from sqlalchemy.engine import URL

from tracer.common.settings import Settings, get_settings
from tracer.db.engine import make_engine
from tracer.db.roles import ROLES
from tracer.ops.migrate import SchemaMissing, migrations, migrator_url, revision_of, set_passwords, tables_in
from tracer.ops.retention import state

FORMAT = "tracer-backup/1"
DUMP, SNAPSHOTS, MANIFEST = "database.dump", "snapshots.tar", "backup.json"
ALL_ROLES = (*ROLES, "app_retention")
COUNTED = (
    "incidents",
    "runs",
    "run_events",
    "evidence",
    "packages",
    "review_events",
    "claims",
    "claim_evidence",
    "retention_events",
    "account_events",
    "reviewers",
)
SESSION_TABLES = ("sessions", "sign_ins", "login_failures")


class BackupError(RuntimeError):
    pass


def libpq(url: URL) -> dict[str, str]:
    given = {
        "PGHOST": url.host,
        "PGPORT": str(url.port) if url.port else None,
        "PGUSER": url.username,
        "PGPASSWORD": str(url.password) if url.password else None,
        "PGDATABASE": url.database,
        "PGSSLMODE": url.query.get("sslmode"),
        "PGSSLROOTCERT": url.query.get("sslrootcert"),
        "PGSSLCERT": url.query.get("sslcert"),
        "PGSSLKEY": url.query.get("sslkey"),
    }
    kept = {name: value for name, value in os.environ.items() if not name.startswith("PG")}
    return kept | {name: str(value) for name, value in given.items() if value}


def run_tool(tool: str, arguments: list[str], url: URL) -> None:
    found = shutil.which(tool)
    if found is None:
        raise BackupError(f"{tool} is not installed here; use the operations image")
    done = subprocess.run([found, *arguments], env=libpq(url), capture_output=True, text=True)
    if done.returncode != 0:
        raise BackupError(f"{tool} failed: {done.stderr.strip()[-600:]}")


def digest_of(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def counts_of(connection: Connection) -> dict[str, int]:
    held = tables_in(connection)
    return {
        name: int(connection.scalar(text(f"select count(*) from {name}")) or 0)
        for name in COUNTED
        if name in held
    }


def known_revisions(config: Config) -> set[str]:
    return {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}


def back_up(engine: Engine, snapshots: Path, target: Path, release: str = "") -> dict[str, Any]:
    folder = target / f"tracer-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    building = folder.with_name(f".{folder.name}.partial")
    building.mkdir(parents=True, mode=0o700)
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            shared = connection.scalar(text("select pg_export_snapshot()"))
            revision, counts = revision_of(connection), counts_of(connection)
            server = str(connection.scalar(text("show server_version")))
            run_tool(
                "pg_dump",
                ["--format=custom", "--no-owner", f"--snapshot={shared}", f"--file={building / DUMP}"],
                engine.url,
            )
            kept = state(engine) if "legal_holds" in tables_in(connection) else {}
        with tarfile.open(building / SNAPSHOTS, "w") as archive:
            for path in sorted(snapshots.iterdir()) if snapshots.is_dir() else []:
                if path.is_dir() and not path.is_symlink() and not path.name.startswith("."):
                    archive.add(path, arcname=path.name)
        told = {
            "format": FORMAT,
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "release": release,
            "schema_revision": revision,
            "server_version": server,
            "rows": counts,
            "retention": kept,
            "files": {name: digest_of(building / name) for name in (DUMP, SNAPSHOTS)},
        }
        (building / MANIFEST).write_text(json.dumps(told, indent=2))
        for name in (DUMP, SNAPSHOTS, MANIFEST):
            (building / name).chmod(0o600)
        building.rename(folder)
    except BaseException:
        shutil.rmtree(building, ignore_errors=True)
        raise
    return {"backup": str(folder), "schema_revision": revision, "rows": counts}


def check(folder: Path) -> dict[str, Any]:
    try:
        told: dict[str, Any] = json.loads((folder / MANIFEST).read_text())
    except (OSError, ValueError) as error:
        raise BackupError(f"{folder} holds no readable backup") from error
    if told.get("format") != FORMAT:
        raise BackupError(f"unknown backup format {told.get('format')!r}")
    for name, digest in told["files"].items():
        if name not in (DUMP, SNAPSHOTS) or digest_of(folder / name) != digest:
            raise BackupError(f"{name} does not match the digest recorded when the backup was made")
    return told


def unpack(archive: Path, snapshots: Path) -> int:
    snapshots.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as held:
        names = sorted({member.name.split("/")[0] for member in held.getmembers()})
        present = [name for name in names if (snapshots / name).exists()]
        if present:
            raise BackupError(f"{len(present)} snapshot folder(s) already exist; restore to an empty folder")
        held.extractall(snapshots, filter="data")
    for name in names:
        for path in (snapshots / name).rglob("*"):
            if path.is_file():
                path.chmod(0o444)
    return len(names)


def restore(engine: Engine, folder: Path, snapshots: Path) -> dict[str, Any]:
    told = check(folder)
    if told["schema_revision"] not in known_revisions(migrations()):
        raise BackupError(
            f"the backup has schema {told['schema_revision']}, which this release does not know;"
            " restore it with the release that made it"
        )
    with engine.begin() as connection:
        if tables_in(connection):
            raise BackupError("the target database is not empty; restore to a new database")
        for role in ALL_ROLES:
            if not connection.scalar(text("select 1 from pg_roles where rolname = :r"), {"r": role}):
                connection.execute(text(f"create role {role} nologin"))
    if snapshots.is_dir() and any(snapshots.iterdir()):
        raise BackupError("the snapshot folder is not empty; restore to an empty folder")
    run_tool(
        "pg_restore",
        ["--no-owner", "--exit-on-error", "--single-transaction", f"--dbname={engine.url.database}"]
        + [str(folder / DUMP)],
        engine.url,
    )
    with engine.begin() as connection:
        found = counts_of(connection)
        if found != told["rows"]:
            raise BackupError(f"the restored rows differ from the backup: {found} against {told['rows']}")
        held = tables_in(connection)
        for table in SESSION_TABLES:
            if table in held:
                connection.execute(text(f"delete from {table}"))
        set_passwords(connection)
    return {
        "restored": str(folder),
        "schema_revision": told["schema_revision"],
        "rows": found,
        "snapshots": unpack(folder / SNAPSHOTS, snapshots),
        "sessions": "ended",
        "retention_at_backup": told["retention"],
        "before_serving": [
            "migrate, unless this release made the backup",
            "place legal holds again that were set after the backup",
            "python -m tracer.ops.retention apply --actor NAME",
            "disable accounts again that were disabled after the backup",
        ],
    }


def main(arguments: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.backup")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "migrate", help="upgrade the schema, set role passwords and create the first accounts"
    )
    backup = commands.add_parser("create", help="write a consistent copy of the database and the snapshots")
    backup.add_argument("target", type=Path)
    backup.add_argument("--release", default="", help="the release that is running, recorded with the copy")
    for name, told in (
        ("check", "verify a backup against its digests"),
        ("restore", "fill an empty database"),
    ):
        commands.add_parser(name, help=told).add_argument("backup", type=Path)
    args = parser.parse_args(arguments)
    settings = settings or get_settings()
    engine = make_engine(migrator_url())
    try:
        if args.command == "create":
            result = back_up(engine, settings.live.snapshots, args.target, args.release)
        elif args.command == "check":
            result = check(args.backup)
        else:
            result = restore(engine, args.backup, settings.live.snapshots)
    except (BackupError, SchemaMissing) as error:
        print(str(error), file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

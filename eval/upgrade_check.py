import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import jsonschema
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from eval.inprocess import ADMIN_URL, ROOT, role_url
from tools.backup import back_up, restore
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer
from tracer.common.settings import Settings
from tracer.db.health import schema_problem
from tracer.domain.package import ApprovalPackage
from tracer.ops.migrate import migrate, revision_of

EARLIER = "ffd1386"
CASES = ("golden_documented", "dq_missing")
PASSWORD = "an upgrade check password"
INVESTIGATE = """
import asyncio, sys, tempfile
from pathlib import Path
from sqlalchemy import create_engine
from eval.inprocess import Engines, ROOT, Runner, prepare_database, role_url, settings_for
database, fresh, labels = sys.argv[1], sys.argv[2] == "fresh", sys.argv[3:]
engines = prepare_database(database) if fresh else Engines(
    *(create_engine(role_url(role, database)) for role in ("migrator", "app_gateway", "app_worker")))
with tempfile.TemporaryDirectory() as folder:
    runner = Runner(engines, settings_for(ROOT / "eval/cases", Path(folder)))
    for label in labels:
        assert asyncio.run(runner.run(label)).package["evidence"]["records"]
"""


def with_earlier_release(tree: Path, database: str, how: str, labels: tuple[str, ...]) -> None:
    done = subprocess.run(
        [sys.executable, "-c", INVESTIGATE, database, how, *labels],
        cwd=tree,
        env=os.environ | {"PYTHONPATH": str(tree)},
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise RuntimeError(f"the earlier release failed: {done.stderr[-1500:]}")


def packages(engine: Engine) -> dict[str, str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("select incident_id || ' ' || revision, content::text from packages")
        ).all()
    return {row[0]: row[1] for row in rows}


def readable(database: str, held: dict[str, str], folder: Path) -> list[str]:
    schema = json.loads((ROOT / "schemas/approval_package.schema.json").read_text())
    wrong = []
    api = create_engine(role_url("app_api", database))
    ensure_reviewer(api, "upgrade-check", PASSWORD)
    with TestClient(create_app(Settings(runs_dir=folder), api)) as client:
        signed_in = client.post(
            "/api/v1/auth/login", json={"username": "upgrade-check", "password": PASSWORD}
        )
        signed_in.raise_for_status()
        for name, content in held.items():
            incident, revision = name.split()
            package = json.loads(content)
            ApprovalPackage.model_validate(package)
            wrong += [
                f"{name}: {error.message[:200]}"
                for error in jsonschema.Draft202012Validator(schema).iter_errors(package)
            ]
            address = f"/api/v1/incidents/{incident}/packages/{revision}"
            answer = client.get(address)
            if answer.status_code != 200 or answer.json()["fingerprint"] != package["fingerprint"]:
                wrong.append(f"{name}: the API answers {answer.status_code}")
            cited = package["evidence"]["records"][0]["evidence_id"]
            if client.get(f"/api/v1/incidents/{incident}/evidence/{cited}").status_code != 200:
                wrong.append(f"{name}: evidence {cited} cannot be opened")
    api.dispose()
    return wrong


def lost_fields(tree: Path) -> list[str]:
    lost = []
    for path in sorted((tree / "schemas").glob("*.json")):
        old, new = json.loads(path.read_text()), json.loads((ROOT / "schemas" / path.name).read_text())
        kinds = {"": (old, new)} | {
            name: (kind, new.get("$defs", {}).get(name, {})) for name, kind in old.get("$defs", {}).items()
        }
        for name, (before, after) in kinds.items():
            gone = set(before.get("properties", {})) - set(after.get("properties", {}))
            lost += [f"{path.name}: {name or 'the document'} lost {field}" for field in sorted(gone)]
    return lost


def examine(tree: Path, work: Path, upgraded: str, returned: str) -> dict[str, Any]:
    with_earlier_release(tree, upgraded, "fresh", CASES)
    engine = create_engine(role_url("migrator", upgraded))
    before = packages(engine)
    made = back_up(engine, work / "none", work / "backups")
    os.environ["TRACER_MIGRATE_URL"] = role_url("migrator", upgraded)
    after = migrate(engine)["revision"]
    wrong = []
    if packages(engine) != before:
        wrong.append("the upgrade changed a stored package")
    if problem := schema_problem(create_engine(role_url("app_api", upgraded))):
        wrong.append(problem)
    wrong += readable(upgraded, before, work)
    wrong += lost_fields(tree)
    engine.dispose()

    back = create_engine(role_url("migrator", returned))
    restore(back, Path(made["backup"]), work / "restored")
    with back.connect() as connection:
        revision = revision_of(connection)
    if revision != made["schema_revision"] or packages(back) != before:
        wrong.append("the rollback did not return the earlier schema and packages")
    with_earlier_release(tree, returned, "existing", CASES[:1])
    if len(packages(back)) != len(before) + 1:
        wrong.append("the earlier release could not go on after the rollback")
    back.dispose()
    return {
        "from_schema": made["schema_revision"],
        "to_schema": after,
        "packages": len(before),
        "rolled_back_to": revision,
        "problems": wrong,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Upgrade a database that an earlier release filled, read its packages with this release,"
        " then restore the backup and go on with the earlier release. Uses throwaway databases only."
    )
    parser.add_argument("--from", dest="earlier", default=EARLIER, help="commit of the earlier release")
    args = parser.parse_args()
    names = [f"tracer_upgrade_{os.getpid()}_{n}" for n in ("up", "back")]
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with tempfile.TemporaryDirectory() as folder:
        tree, work = Path(folder) / "earlier", Path(folder) / "work"
        work.mkdir()
        subprocess.run(
            ["git", "worktree", "add", "--quiet", "--detach", str(tree), args.earlier], cwd=ROOT, check=True
        )
        try:
            with admin.connect() as connection:
                connection.execute(text(f"create database {names[1]}"))
            found = examine(tree, work, *names)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=ROOT, check=True)
            with admin.connect() as connection:
                for name in names:
                    connection.execute(text(f"drop database if exists {name} with (force)"))
            admin.dispose()
    print(json.dumps({"earlier_release": args.earlier, **found}, indent=2))
    sys.exit(1 if found["problems"] else 0)


if __name__ == "__main__":
    main()

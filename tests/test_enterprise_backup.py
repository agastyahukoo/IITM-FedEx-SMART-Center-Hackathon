import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from eval.inprocess import ADMIN_URL, Engines, own_database, role_url
from tests.test_enterprise_access_matrix import seed
from tools import backup
from tools.backup import BackupError, back_up, check, main, restore
from tracer.api.deps import ensure_reviewer
from tracer.common.settings import LiveConfig, Settings, get_settings
from tracer.db import roles
from tracer.ops.migrate import migrate, set_passwords

pytestmark = pytest.mark.skipif(shutil.which("pg_dump") is None, reason="needs the PostgreSQL client tools")


@pytest.fixture(scope="module", autouse=True)
def client_tools() -> Iterator[None]:
    found = sorted(Path("/usr/lib/postgresql").glob("*/bin"))
    before = os.environ["PATH"]
    if found:
        os.environ["PATH"] = f"{found[-1]}:{before}"
    yield
    os.environ["PATH"] = before


@pytest.fixture(scope="module")
def running() -> Iterator[Engines]:
    with own_database("tracer_backup_test") as engines:
        seed(engines.migrator)
        ensure_reviewer(engines.migrator, "rita", "correct horse")
        with engines.migrator.begin() as connection:
            reviewer = connection.scalar(text("select reviewer_id from reviewers where username = 'rita'"))
            connection.execute(
                text(
                    "insert into sessions (token_hash, reviewer_id, csrf_secret, expires_at)"
                    " values ('s', :r, 'c', now() + interval '1 hour')"
                ),
                {"r": reviewer},
            )
        yield engines


@pytest.fixture
def empty() -> Iterator[Engine]:
    name = f"tracer_restore_test_{os.getpid()}"
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"drop database if exists {name} with (force)"))
        connection.execute(text(f"create database {name}"))
    engine = create_engine(role_url("migrator", name))
    yield engine
    engine.dispose()
    with admin.connect() as connection:
        connection.execute(text(f"drop database {name} with (force)"))
    admin.dispose()


@pytest.fixture
def snapshots(tmp_path: Path) -> Path:
    root = tmp_path / "snapshots"
    for name in ("run_1", "run_2", ".run_3.building"):
        (root / name).mkdir(parents=True)
    (root / "run_1" / "runs.json").write_text('{"runs": []}')
    os.link(root / "run_1" / "runs.json", root / "run_2" / "runs.json")
    (root / "run_1" / "runs.json").chmod(0o444)
    return root


def packages(engine: Engine) -> list[tuple[str, str]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("select incident_id, content::text from packages order by incident_id, revision")
        )
        return [(row[0], row[1]) for row in rows]


def test_a_backup_restores_every_record_rule_and_snapshot(
    running: Engines, empty: Engine, snapshots: Path, tmp_path: Path
) -> None:
    made = back_up(running.migrator, snapshots, tmp_path / "backups", "1.0")
    folder = Path(made["backup"])
    assert {p.stat().st_mode & 0o777 for p in folder.iterdir()} == {0o600}
    assert check(folder)["release"] == "1.0" and made["rows"]["packages"] > 0
    told = restore(empty, folder, tmp_path / "restored")
    assert told["rows"] == made["rows"] and told["snapshots"] == 2
    assert packages(empty) == packages(running.migrator)
    assert (tmp_path / "restored/run_2/runs.json").read_text() == '{"runs": []}'
    assert not (tmp_path / "restored/run_1/runs.json").stat().st_mode & 0o222
    with empty.connect() as connection:
        assert connection.scalar(text("select count(*) from sessions")) == 0
        assert connection.scalar(text("select count(*) from pg_policies")) > 20
    with pytest.raises(DBAPIError, match="immutable"), empty.begin() as connection:
        connection.execute(text("update packages set fingerprint = 'x'"))
    worker = create_engine(role_url("app_worker", str(empty.url.database)))
    with worker.connect() as connection:
        assert connection.scalar(text("select count(*) from packages")) == made["rows"]["packages"]
    with pytest.raises(DBAPIError), worker.begin() as connection:
        connection.execute(text("delete from packages"))
    worker.dispose()


def test_a_backup_is_never_restored_over_existing_data(
    running: Engines, empty: Engine, snapshots: Path, tmp_path: Path
) -> None:
    folder = Path(back_up(running.migrator, snapshots, tmp_path / "backups")["backup"])
    before = packages(running.migrator)
    with pytest.raises(BackupError, match="database is not empty"):
        restore(running.migrator, folder, tmp_path / "restored")
    with pytest.raises(BackupError, match="snapshot folder is not empty"):
        restore(empty, folder, snapshots)
    assert packages(running.migrator) == before


def test_a_changed_or_newer_backup_is_refused(
    running: Engines, empty: Engine, snapshots: Path, tmp_path: Path
) -> None:
    folder = Path(back_up(running.migrator, snapshots, tmp_path / "backups")["backup"])
    told = json.loads((folder / "backup.json").read_text())
    (folder / "backup.json").write_text(json.dumps(told | {"schema_revision": "9999"}))
    with pytest.raises(BackupError, match="restore it with the release that made it"):
        restore(empty, folder, tmp_path / "restored")
    (folder / "backup.json").write_text(json.dumps(told))
    with (folder / "database.dump").open("ab") as dump:
        dump.write(b"x")
    with pytest.raises(BackupError, match=r"database\.dump does not match"):
        restore(empty, folder, tmp_path / "restored")
    with pytest.raises(BackupError, match="no readable backup"):
        check(tmp_path)


def test_a_failed_backup_leaves_nothing_that_looks_complete(
    running: Engines, snapshots: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup.shutil, "which", lambda _: "/bin/false")
    with pytest.raises(BackupError, match="pg_dump failed"):
        back_up(running.migrator, snapshots, tmp_path / "backups")
    assert list((tmp_path / "backups").iterdir()) == []


def test_migrating_again_changes_nothing_and_creates_the_first_account(
    empty: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    account = tmp_path / "admin"
    account.write_text("first-admin:a long first password\n")
    monkeypatch.setenv("TRACER_ADMIN_FILE", str(account))
    monkeypatch.setenv("TRACER_MIGRATE_URL", empty.url.render_as_string(hide_password=False))
    first, second = migrate(empty), migrate(empty)
    assert first == second and first["accounts_checked"] == 1
    with empty.connect() as connection:
        assert connection.execute(text("select username, role from reviewers")).all() == [
            ("first-admin", "admin")
        ]


def test_role_passwords_come_from_files_and_are_required_in_production(
    running: Engines, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(roles, "ROLES", ("app_rotated",))
    monkeypatch.setattr(roles, "get_settings", lambda: Settings(deployment="production"))
    with pytest.raises(SystemExit, match="app_rotated"):
        roles.role_passwords()
    secret = tmp_path / "password"
    secret.write_text("it's 100% :new\n")
    monkeypatch.setenv("TRACER_PASSWORD_APP_ROTATED_FILE", str(secret))
    assert roles.role_passwords() == {"app_rotated": "it's 100% :new"}
    with running.migrator.begin() as connection:
        connection.execute(text("drop role if exists app_rotated"))
        connection.execute(text("create role app_rotated nologin"))
        try:
            set_passwords(connection)
            held = connection.execute(
                text(
                    "select rolcanlogin, rolpassword is not null from pg_authid where rolname = 'app_rotated'"
                )
            ).one()
            assert tuple(held) == (True, True)
        finally:
            connection.execute(text("drop role app_rotated"))


def test_the_command_reports_a_refusal_and_keeps_passwords_out_of_it(
    running: Engines, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    get_settings.cache_clear()
    url = running.migrator.url.render_as_string(hide_password=False)
    monkeypatch.setenv("TRACER_MIGRATE_URL", url)
    settings = Settings(live=LiveConfig(snapshots=tmp_path / "none"))
    assert main(["create", str(tmp_path / "out")], settings) == 0
    folder = json.loads(capsys.readouterr().out)["backup"]
    assert main(["check", folder], settings) == 0
    assert main(["restore", folder], settings) == 1
    said = capsys.readouterr()
    assert "not empty" in said.err and url not in said.err + said.out

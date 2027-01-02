import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from eval.inprocess import ROOT, Engines, own_database, role_url
from tracer.common.settings import LiveConfig, get_settings
from tracer.db.engine import make_engine
from tracer.db.roles import IMMUTABLE_TABLES
from tracer.gateway.collect import CollectionError, clear_leftovers, collect
from tracer.ops.retention import expire, main, place_hold, plan, release_hold, rows, set_policy, state

PACKAGE = json.loads((ROOT / "docs/example/package.json").read_text())
PRIVATE = "private-customer-value"


@dataclass
class Kept:
    engines: Engines
    retention: Engine
    live: LiveConfig

    def incident(self, name: str, days: int, project: str = "orders", status: str = "approved") -> None:
        folder = self.live.snapshots / f"run-{name}"
        folder.mkdir(parents=True)
        (folder / "records.json").write_text(PRIVATE)
        values = {
            "i": name,
            "p": project,
            "s": status,
            "d": days,
            "r": f"run-{name}",
            "g": f"signal-{name}",
            "c": json.dumps(PACKAGE),
            "h": f"bundle-{name}",
            "m": json.dumps({"project": project, "collection": {"snapshot": f"run-{name}"}}),
            "e": json.dumps({"note": PRIVATE}),
        }
        when = "now() - make_interval(days => :d)"
        with self.engines.migrator.begin() as connection:
            connection.execute(text("select set_config('tracer.lease_token', 'seed', true)"))
            for statement in (
                "insert into incidents (incident_id, environment, project_scope, status, created_at, current_revision)"
                f" values (:i, 'production', :p, :s, {when}, 1)",
                "insert into runs (run_id, incident_id, data_cutoff, status, lease_token, lease_expires_at, created_at)"
                f" values (:r, :i, now(), 'running', 'seed', now() + interval '1 hour', {when})",
                "insert into run_scopes (run_id, scope) values (:r, '{}')",
                "insert into packages (incident_id, revision, run_id, fingerprint, content, created_at)"
                f" values (:i, 1, :r, 'print-1', cast(:c as jsonb), {when})",
                "update runs set status = 'completed', lease_token = null where run_id = :r",
                "insert into signals (signal_id, source, source_event_id, environment, project_scope, fired_at, rule,"
                " resource_ref) values (:g, 'monitor', :g, 'production', :p, now(), 'late', '{}')",
                "insert into incident_signals (incident_id, signal_id, grouping_reason) values (:i, :g, 'primary')",
                "insert into evidence (incident_id, evidence_id, run_id, capability, source_type, locator, locator_key,"
                " origin_key, retrieval_time, sha256, values)"
                " values (:i, 'E1', :r, 'x', 'x', '{}', 'k', 'k', now(), 'k', cast(:e as jsonb))",
                "insert into evidence_reads (run_id, evidence_id, incident_id, retrieval_time) values (:r, 'E1', :i, now())",
                "insert into claims (incident_id, run_id, claim_id, status, data) values (:i, :r, 'C1', 'supported', '{}')",
                "insert into claim_evidence (incident_id, claim_id, evidence_id, role) values (:i, 'C1', 'E1', 'supports')",
                "insert into run_events (run_id, seq, ts, stage, type, payload)"
                " values (:r, 1, now(), 'observe', 'note', cast(:e as jsonb))",
                "insert into review_events (incident_id, revision, fingerprint, decision, reviewer_id, reason,"
                f" idempotency_key, created_at) values (:i, 1, 'print-1', 'approve', 'rv', 'agreed', :i, {when})",
                "insert into derivations (incident_id, derivation_id, run_id, kind, inputs, method, parameters, result)"
                " values (:i, 'D1', :r, 'x', '[]', 'x', '{}', '{}')",
                "insert into assets (incident_id, handle, asset_type) values (:i, 'h', 'table')",
                "insert into edges (incident_id, from_handle, to_handle, verification) values (:i, 'a', 'b', 'x')",
                "insert into hypotheses (incident_id, run_id, hypothesis_id, status, data)"
                " values (:i, :r, 'H1', 'open', '{}')",
                "insert into resource_handles (handle, incident_id, resource_type, display_name, native_identity,"
                " identity_key) values (:g, :i, 'table', 't', '{}', 'k')",
                "insert into findings (project, key, group_id, alert, status, incident_id)"
                " values (:p, 'k', 'g', '{}', 'raised', :i)",
                "insert into usage (run_id, data) values (:r, '{}')",
                "insert into aliases (incident_id, kind, value_hash, n) values (:i, 'email', 'h', 1)",
                "insert into attempts (attempt_id, run_id, incident_id, capability, outcome) values (:r, :r, :i, 'x', 'ok')",
                f"insert into past_incidents (incident_id, closed_at, summary, body) values (:i, {when}, '{{}}', 'closed')",
                "insert into bundles (bundle_handle, path, label, meta) values (:h, :r, :r, cast(:m as jsonb))",
                "insert into questions (question_id, incident_id, revision, asked_by, question, answer)"
                " values (:i, :i, 1, 'rv', 'why?', cast(:e as jsonb))",
                "insert into notify_channels (channel_id, kind, label, host, sealed_address, added_by)"
                " values ('c1', 'slack', 'Data team', 'hooks.slack.com', 'sealed', 'Dana') on conflict do nothing",
                "insert into notices (channel_id, run_id, incident_id, body) values ('c1', :r, :i, cast(:e as jsonb))",
            ):
                connection.execute(text(statement), values)

    def counts(self, name: str) -> dict[str, int]:
        found = {}
        with self.engines.migrator.connect() as connection:
            columns = connection.execute(
                text(
                    "select table_name, column_name from information_schema.columns c join pg_class k"
                    " on k.relname = c.table_name and k.relkind = 'r' where table_schema = 'public'"
                    " and column_name in ('incident_id', 'run_id') and table_name <> 'legal_holds'"
                )
            ).all()
            for table, column in columns:
                key = name if column == "incident_id" else f"run-{name}"
                found[f"{table}.{column}"] = connection.scalar(
                    text(f"select count(*) from {table} where {column} = :k"), {"k": key}
                )
        return found


@pytest.fixture
def kept(tmp_path: Path) -> Iterator[Kept]:
    with own_database("tracer_retention_test") as engines:
        name = str(engines.migrator.url.database)
        with engines.migrator.begin() as connection:
            connection.execute(text("select pg_advisory_xact_lock(7270118)"))
            connection.execute(text("alter role app_retention login password 'app_retention'"))
        retention = make_engine(role_url("app_retention", name))
        yield Kept(engines, retention, LiveConfig(snapshots=tmp_path / "snapshots"))
        retention.dispose()


def test_a_dry_run_changes_nothing_and_expiry_follows_the_plan(kept: Kept) -> None:
    kept.incident("old", 40)
    kept.incident("new", 5)
    kept.incident("open", 40, status="awaiting_review")
    kept.incident("elsewhere", 400, project="billing")
    set_policy(kept.retention, "Dana", "orders", 30, 10, False)
    before = plan(kept.retention)
    assert {(r["kind"], r["subject"]) for r in before["expire"]} == {
        ("incident", "old"),
        ("snapshot", "run-old"),
        ("snapshot", "run-open"),
    }
    assert [(r["subject"], r["kept_by"]) for r in before["kept"]] == [("open", "no decision yet")]
    assert plan(kept.retention) == before and all(kept.counts("old").values())
    result = expire(kept.retention, kept.live, "Dana")
    assert result["expired"] == ["incident old", "snapshot run-open"] and result["failed"] == []
    assert not any(kept.counts("old").values())
    assert sorted(p.name for p in kept.live.snapshots.iterdir()) == ["run-elsewhere", "run-new"]
    for name in ("new", "open", "elsewhere"):
        assert all(kept.counts(name).values())
    assert plan(kept.retention)["expire"] == []


def test_deletion_is_recorded_without_the_deleted_content(kept: Kept) -> None:
    kept.incident("old", 40)
    set_policy(kept.retention, "Dana", "orders", 30, None, False)
    expire(kept.retention, kept.live, "Dana")
    events = rows(kept.retention, "select * from retention_events order by id")
    assert [e["action"] for e in events] == ["policy_set", "incident_expired"]
    detail = events[1]["detail"]
    assert events[1]["actor"] == "Dana" and events[1]["subject"] == "old"
    assert [(r["revision"], r["fingerprint"]) for r in detail["revisions"]] == [(1, "print-1")]
    assert detail["decisions"][0]["decision"] == "approve" and detail["runs"] == ["run-old"]
    assert PRIVATE not in json.dumps(events)
    for engine in (kept.retention, kept.engines.migrator):
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("delete from retention_events"))


def test_holds_stop_expiry_until_they_are_released(kept: Kept) -> None:
    kept.incident("held", 40)
    kept.incident("free", 40)
    set_policy(kept.retention, "Dana", "orders", 30, 1, False)
    hold = place_hold(kept.retention, "Lee", "orders", "matter 7", "held")
    assert {r["subject"] for r in plan(kept.retention)["kept"]} == {"held", "run-held"}
    assert expire(kept.retention, kept.live, "Dana")["expired"] == ["incident free"]
    assert all(kept.counts("held").values()) and (kept.live.snapshots / "run-held").is_dir()
    whole = place_hold(kept.retention, "Lee", "orders", "matter 8")
    assert release_hold(kept.retention, "Lee", hold) and not release_hold(kept.retention, "Lee", hold)
    assert expire(kept.retention, kept.live, "Dana")["expired"] == []
    for kind, subject in (("incident", "held"), ("snapshot", "run-held")):
        with pytest.raises(DBAPIError, match="not due"), kept.retention.begin() as connection:
            connection.execute(text("select tracer_expire('Dana', :k, :s)"), {"k": kind, "s": subject})
    assert [h["hold_id"] for h in state(kept.retention)["holds"]] == [whole]
    assert release_hold(kept.retention, "Lee", whole)
    assert expire(kept.retention, kept.live, "Dana")["expired"] == ["incident held"]


def test_a_hold_that_arrives_during_expiry_waits_and_expiry_that_follows_a_hold_stops(kept: Kept) -> None:
    kept.incident("race", 40)
    set_policy(kept.retention, "Dana", "orders", 30, None, False)
    outcome: list[str] = []

    def late() -> None:
        try:
            with kept.retention.begin() as connection:
                connection.execute(text("select tracer_expire('Dana', 'incident', 'race')"))
            outcome.append("expired")
        except DBAPIError:
            outcome.append("kept")

    with kept.retention.begin() as connection:
        connection.execute(text("select tracer_place_hold('Lee', 'h1', 'orders', 'race', 'matter')"))
        thread = threading.Thread(target=late)
        thread.start()
        time.sleep(0.3)
        assert outcome == []
    thread.join(10)
    assert outcome == ["kept"] and all(kept.counts("race").values())


def test_an_active_investigation_is_never_expired(kept: Kept) -> None:
    kept.incident("busy", 40)
    set_policy(kept.retention, "Dana", "orders", 1, 0, True)
    with kept.engines.migrator.begin() as connection:
        connection.execute(text("update runs set status = 'queued'"))
    assert {r["kept_by"] for r in plan(kept.retention)["kept"]} == {"investigation in progress"}
    assert expire(kept.retention, kept.live, "Dana")["expired"] == []


def test_files_that_cannot_be_removed_leave_the_records_for_the_next_attempt(kept: Kept) -> None:
    kept.incident("stuck", 40)
    set_policy(kept.retention, "Dana", "orders", 30, None, False)

    def refuse(path: Path) -> None:
        raise PermissionError(path)

    failed = expire(kept.retention, kept.live, "Dana", refuse)
    assert failed["failed"] == ["incident stuck: PermissionError"] and failed["expired"] == []
    assert all(kept.counts("stuck").values())
    shutil.rmtree(kept.live.snapshots / "run-stuck")
    assert expire(kept.retention, kept.live, "Dana")["expired"] == ["incident stuck"]


def test_a_linked_snapshot_folder_is_never_followed(kept: Kept, tmp_path: Path) -> None:
    kept.incident("linked", 40)
    outside = tmp_path / "outside"
    shutil.move(kept.live.snapshots / "run-linked", outside)
    (kept.live.snapshots / "run-linked").symlink_to(outside)
    set_policy(kept.retention, "Dana", "orders", 30, None, False)
    assert expire(kept.retention, kept.live, "Dana")["failed"] == ["incident linked: OSError"]
    assert (outside / "records.json").is_file()


def test_investigating_services_cannot_delete_or_change_retention(kept: Kept) -> None:
    kept.incident("old", 40)
    set_policy(kept.retention, "Dana", "orders", 30, None, False)
    name = str(kept.engines.migrator.url.database)
    for role in ("app_api", "app_worker", "app_gateway", "app_models"):
        engine = create_engine(role_url(role, name))
        attempts = [f"delete from {table}" for table in ("incidents", "runs", *IMMUTABLE_TABLES)]
        attempts += [
            "select tracer_expire('x', 'incident', 'old')",
            "select tracer_set_retention('x', 'orders', 1, 0, true)",
            "select tracer_release_hold('x', 'h')",
            "select * from tracer_retention_plan()",
            "select * from legal_holds",
        ]
        for statement in attempts:
            with pytest.raises(DBAPIError, match="permission denied"), engine.begin() as connection:
                connection.execute(text(statement))
        engine.dispose()
    direct = [f"delete from {table}" for table in ("incidents", "evidence", "packages")]
    direct += [
        "select * from evidence",
        "update retention_policies set package_days = 1",
        "insert into legal_holds (hold_id, project_scope, reason, placed_by) values ('h', 'p', 'r', 'x')",
        "select tracer_place_hold('', 'h', 'orders', null, 'reason')",
        "select tracer_place_hold('Lee', 'h', 'orders', null, '  ')",
        "select tracer_place_hold('Lee', 'h', 'billing', 'old', 'reason')",
    ]
    for statement in direct:
        with pytest.raises(DBAPIError), kept.retention.begin() as connection:
            connection.execute(text(statement))
    assert all(kept.counts("old").values())
    with pytest.raises(DBAPIError, match="immutable"), kept.engines.migrator.begin() as connection:
        connection.execute(text("delete from packages"))


def test_expired_sessions_are_cleared(kept: Kept) -> None:
    with kept.engines.migrator.begin() as connection:
        connection.execute(
            text("insert into reviewers (reviewer_id, username, password_hash) values ('r', 'r', 'x')")
        )
        connection.execute(
            text(
                "insert into sessions (token_hash, reviewer_id, csrf_secret, expires_at) values"
                " ('old', 'r', 'c', now() - interval '1 minute'), ('live', 'r', 'c', now() + interval '1 hour')"
            )
        )
    assert expire(kept.retention, kept.live, "Dana")["sessions"] == ["1"]
    with kept.engines.migrator.connect() as connection:
        assert connection.scalars(text("select token_hash from sessions")).all() == ["live"]


def test_a_restored_backup_is_expired_again_before_it_is_served(kept: Kept, tmp_path: Path) -> None:
    kept.incident("old", 40)
    kept.incident("held", 40)
    set_policy(kept.retention, "Dana", "orders", 30, None, False)
    place_hold(kept.retention, "Lee", "orders", "matter 7", "held")
    source = str(kept.engines.migrator.url.database)
    target, dump = f"{source}_restored", tmp_path / "backup.dump"
    env = os.environ | {"PGPASSWORD": "migrator"}
    link = ["-h", "localhost", "-U", "migrator"]
    subprocess.run(["pg_dump", *link, "-Fc", "-f", str(dump), source], check=True, env=env)
    shutil.copytree(kept.live.snapshots, tmp_path / "copy")
    expire(kept.retention, kept.live, "Dana")
    assert not any(kept.counts("old").values())
    subprocess.run(["createdb", *link, target], check=True, env=env)
    engines = [create_engine(role_url(role, target)) for role in ("migrator", "app_worker", "app_retention")]
    try:
        subprocess.run(["pg_restore", *link, "--exit-on-error", "-d", target, str(dump)], check=True, env=env)
        again = Kept(
            Engines(engines[0], engines[1], engines[1]), engines[2], LiveConfig(snapshots=tmp_path / "copy")
        )
        assert all(again.counts("old").values())
        assert expire(again.retention, again.live, "Dana")["expired"] == ["incident old"]
        assert not any(again.counts("old").values()) and all(again.counts("held").values())
        assert not (tmp_path / "copy" / "run-old").exists() and (tmp_path / "copy" / "run-held").is_dir()
    finally:
        for engine in engines:
            engine.dispose()
        subprocess.run(["dropdb", *link, "--force", target], check=True, env=env)


def test_failed_collections_leave_no_raw_data(tmp_path: Path) -> None:
    source = tmp_path / "sources" / "orders"
    source.mkdir(parents=True)
    (source / "records.json").write_text("{" + PRIVATE)
    config = LiveConfig(root=tmp_path / "sources", snapshots=tmp_path / "snapshots", max_files=1)
    scope = {"project": "orders", "alert": {"fired_at": "2026-12-01T00:00:00Z", "resource": {"name": "t"}}}
    (source / "second.json").write_text("{}")
    with pytest.raises(CollectionError):
        collect(config, "run-a", scope)
    assert list(config.snapshots.iterdir()) == []
    for name in (".staging-crashed", ".building-crashed", "run-kept"):
        (config.snapshots / name).mkdir()
    assert clear_leftovers(config, 3600) == []
    for path in config.snapshots.iterdir():
        os.utime(path, (time.time() - 7200, time.time() - 7200))
    assert clear_leftovers(config, 3600) == [".building-crashed", ".staging-crashed"]
    assert [p.name for p in config.snapshots.iterdir()] == ["run-kept"]


def test_the_command_line_plans_applies_and_reports(
    kept: Kept, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = kept.retention.url.render_as_string(hide_password=False)
    monkeypatch.setenv("TRACER_DB__RETENTION_URL", url)
    monkeypatch.setenv("TRACER_LIVE__SNAPSHOTS", str(kept.live.snapshots))
    get_settings.cache_clear()
    try:
        kept.incident("old", 40)

        def run(*arguments: str) -> object:
            assert main(list(arguments)) == 0
            return json.loads(capsys.readouterr().out)

        run("policy", "orders", "--packages", "30", "--actor", "Dana")
        hold = run("hold", "orders", "--reason", "matter 7", "--actor", "Lee")
        assert run("plan") == {"expire": [], "kept": plan(kept.retention)["kept"]}
        run("release", hold["hold"], "--actor", "Lee")  # type: ignore[index]
        assert run("apply", "--actor", "Dana")["expired"] == ["incident old"]  # type: ignore[index]
        assert len(run("events")) == 4  # type: ignore[arg-type]
        assert run("state")["holds"] == []  # type: ignore[index]
        assert main(["release", "missing", "--actor", "Lee"]) == 1
    finally:
        get_settings.cache_clear()


def test_the_migration_can_be_reversed_until_retention_is_used(kept: Kept) -> None:
    env = os.environ | {"TRACER_MIGRATE_URL": kept.engines.migrator.url.render_as_string(hide_password=False)}

    def alembic(*arguments: str) -> int:
        command = [sys.executable, "-m", "alembic", *arguments]
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True).returncode

    assert alembic("downgrade", "0007") == 0 and alembic("upgrade", "head") == 0
    set_policy(kept.retention, "Dana", "orders", 30, None, False)
    assert alembic("downgrade", "0007") != 0

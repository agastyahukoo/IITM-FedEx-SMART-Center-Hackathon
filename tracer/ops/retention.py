import argparse
import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from tracer.common.ids import new_hold_id
from tracer.common.settings import LiveConfig, get_settings
from tracer.common.timeutil import iso
from tracer.db.engine import make_engine
from tracer.gateway.collect import LEFTOVER_S, clear_leftovers

Remove = Callable[[Path], None]


def rows(engine: Engine, statement: str) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        found = connection.execute(text(statement)).mappings().all()
    return [{k: iso(v) if hasattr(v, "isoformat") else v for k, v in row.items()} for row in found]


def set_policy(
    engine: Engine, actor: str, project: str, packages: int | None, snapshots: int | None, undecided: bool
) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("select tracer_set_retention(:a, :p, :d, :s, :u)"),
            {"a": actor, "p": project, "d": packages, "s": snapshots, "u": undecided},
        )


def place_hold(engine: Engine, actor: str, project: str, reason: str, incident: str | None = None) -> str:
    hold = new_hold_id()
    with engine.begin() as connection:
        connection.execute(
            text("select tracer_place_hold(:a, :h, :p, cast(:i as varchar), :r)"),
            {"a": actor, "h": hold, "p": project, "i": incident, "r": reason},
        )
    return hold


def release_hold(engine: Engine, actor: str, hold: str) -> bool:
    with engine.begin() as connection:
        return bool(connection.scalar(text("select tracer_release_hold(:a, :h)"), {"a": actor, "h": hold}))


def plan(engine: Engine) -> dict[str, list[dict[str, Any]]]:
    found = rows(
        engine,
        "select kind, project, subject, incident, status, last_activity, due_at, kept_by, due_at <= now() as due"
        " from tracer_retention_plan()",
    )
    due = [r for r in found if r.pop("due")]
    return {
        "expire": [r for r in due if r["kept_by"] is None],
        "kept": [r for r in due if r["kept_by"] is not None],
    }


def remove_folder(path: Path) -> None:
    if path.is_symlink():
        raise OSError("a snapshot folder may not be a link")
    if path.exists():
        shutil.rmtree(path)


def expire(
    engine: Engine, config: LiveConfig, actor: str, remove: Remove = remove_folder
) -> dict[str, list[str]]:
    root = config.snapshots.resolve()
    done: list[str] = []
    failed: list[str] = []
    wanted = sorted(plan(engine)["expire"], key=lambda r: (r["kind"] != "incident", r["due_at"]))
    removed: set[str] = set()
    for item in wanted:
        if item["incident"] in removed:
            continue
        name = f"{item['kind']} {item['subject']}"
        try:
            with engine.begin() as connection:
                folders = connection.scalars(
                    text("select tracer_expire(:a, :k, :s)"),
                    {"a": actor, "k": item["kind"], "s": item["subject"]},
                ).all()
                for folder in folders:
                    path = root / folder
                    if path.parent != root:
                        raise OSError("a snapshot must sit directly in the snapshot folder")
                    remove(path)
        except Exception as error:
            failed.append(f"{name}: {type(error).__name__}")
            continue
        done.append(name)
        if item["kind"] == "incident":
            removed.add(item["incident"])
    with engine.begin() as connection:
        sessions = connection.scalar(text("select tracer_expire_sessions()"))
    return {
        "expired": done,
        "failed": failed,
        "leftovers": clear_leftovers(config, LEFTOVER_S),
        "sessions": [str(sessions)],
    }


def state(engine: Engine) -> dict[str, list[dict[str, Any]]]:
    return {
        "policies": rows(engine, "select * from retention_policies order by project_scope"),
        "holds": rows(engine, "select * from legal_holds where released_at is null order by placed_at"),
    }


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tracer.ops.retention")
    commands = parser.add_subparsers(dest="command", required=True)
    policy = commands.add_parser("policy", help="set how long one project keeps its records")
    policy.add_argument("project")
    policy.add_argument("--packages", type=int, help="days after the last activity; omit to keep")
    policy.add_argument("--snapshots", type=int, help="days after collection; omit to keep")
    policy.add_argument("--expire-undecided", action="store_true")
    hold = commands.add_parser("hold", help="stop expiry for a project or one incident")
    hold.add_argument("project")
    hold.add_argument("--incident")
    hold.add_argument("--reason", required=True)
    release = commands.add_parser("release", help="end a legal hold")
    release.add_argument("hold")
    apply = commands.add_parser("apply", help="delete what the plan lists")
    for command in (policy, hold, release, apply):
        command.add_argument("--actor", required=True, help="the person responsible for this change")
    commands.add_parser("plan", help="show what would be deleted and what is kept")
    commands.add_parser("state", help="print policies and active holds")
    commands.add_parser("events", help="print the retention audit trail")
    args = parser.parse_args(arguments)
    settings = get_settings()
    engine = make_engine(settings.db.retention_url.get_secret_value())
    result: Any
    if args.command == "policy":
        set_policy(engine, args.actor, args.project, args.packages, args.snapshots, args.expire_undecided)
        result = state(engine)
    elif args.command == "hold":
        result = {"hold": place_hold(engine, args.actor, args.project, args.reason, args.incident)}
    elif args.command == "release":
        result = {"released": release_hold(engine, args.actor, args.hold)}
    elif args.command == "apply":
        result = expire(engine, settings.live, args.actor)
    elif args.command == "plan":
        result = plan(engine)
    elif args.command == "events":
        result = rows(engine, "select * from retention_events order by id")
    else:
        result = state(engine)
    print(json.dumps(result, indent=2))
    failed = isinstance(result, dict) and (result.get("failed") or result.get("released") is False)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

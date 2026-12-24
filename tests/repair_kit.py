import asyncio
import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from eval.generator.scenarios import Names, Scenario, build
from eval.inprocess import CaseRun, Engines, Runner, settings_for
from tests.fakes import ScriptedModelClient
from tracer.exports.render import render_html, render_markdown
from tracer.exports.trace import trace_ndjson, usage_of

Files = dict[str, Any]
Change = Callable[[Files], None]

HARBOR = Names(
    dashboard="harbor-toll-board",
    extract="harbor-toll-export",
    stage="harbor_shape_tolls",
    publish="harbor_publish_tolls",
    refresh="harbor_redraw_tolls",
    pipeline="harbor_toll_flow",
    source_table="harbor_raw_tolls",
    producer="harbor-toll-gate",
    repo="harbor-models",
    sql_path="models/tolls_shape.sql",
    old_field="toll_pence",
    new_field="toll_minor_units",
    reader_rev="rev-hbm-12",
    new_producer_rev="v5.3.0",
    old_producer_rev="v5.2.8",
    job_prefix="hjob",
    project="harbor-prod",
    unrelated="harbor-crew-rota",
    identity="sa-harbor-loader",
    owner="team-port-insight",
    consumer_owner="team-port-finance",
)


def write_files(root: Path, name: str, files: Files) -> Path:
    target = root / name
    for relative, content in files.items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            path.write_text(content)
        elif relative.endswith(".jsonl"):
            path.write_text("\n".join(json.dumps(row) for row in content) + "\n")
        else:
            path.write_text(json.dumps(content, indent=1) + "\n")
    return target


def files_for(mode: str, name: str, change: Change | None = None, names: Names = HARBOR) -> Files:
    files = build(Scenario(name, mode=mode, names=names))
    if change:
        change(files)
    return files


@dataclass
class Investigated:
    package: dict[str, Any]
    events: list[dict[str, Any]]
    surfaces: dict[str, str]
    model_calls: list[tuple[str, str]] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        return str(self.package["observation"]["verdict"])

    @property
    def diagnosis(self) -> dict[str, Any]:
        return dict(self.package["diagnosis"])

    @property
    def advice(self) -> dict[str, Any]:
        return dict(self.package["recommendation"])

    def records(self, source_type: str) -> list[dict[str, Any]]:
        return [r for r in self.package["evidence"]["records"] if r["source_type"] == source_type]

    def record(self, evidence_id: str) -> dict[str, Any]:
        return next(r for r in self.package["evidence"]["records"] if r["evidence_id"] == evidence_id)

    def claims(self, relation: str) -> list[dict[str, Any]]:
        return [c for c in self.diagnosis["claims"] if c["relation"] == relation]

    def cited(self, relation: str) -> list[dict[str, Any]]:
        found = [i for c in self.claims(relation) for i in c["supporting_ids"] if i.startswith("E")]
        return [self.record(i) for i in dict.fromkeys(found)]


class Lab:
    def __init__(self, root: Path, migrator: Engine, gateway: Engine, worker: Engine) -> None:
        self.root, self.engines = root, Engines(migrator, gateway, worker)
        self.count = 0

    def investigate(
        self, files: Files, name: str, model: ScriptedModelClient | None = None, **settings: Any
    ) -> Investigated:
        self.count += 1
        base = self.root / f"run{self.count}"
        write_files(base / "bundles", name, files)
        return self.run_folder(base, name, model, **settings)

    def run_folder(
        self, base: Path, name: str, model: ScriptedModelClient | None = None, **settings: Any
    ) -> Investigated:
        runner = Runner(self.engines, settings_for(base / "bundles", base / "runs", **settings), model)
        run: CaseRun = asyncio.run(runner.run(name))
        with self.engines.migrator.connect() as connection:
            run_id = run.package["identity"]["run_id"]
            surfaces = {
                "package.json": json.dumps(run.package),
                "report.html": render_html(run.package),
                "report.md": render_markdown(run.package),
                "trace.ndjson": trace_ndjson(connection, run_id),
                "usage.json": json.dumps(usage_of(connection, run_id)),
                "model payloads": json.dumps(model.calls if model else []),
            }
        shutil.rmtree(base / "bundles", ignore_errors=True)
        return Investigated(run.package, run.events, surfaces, list(model.calls) if model else [])

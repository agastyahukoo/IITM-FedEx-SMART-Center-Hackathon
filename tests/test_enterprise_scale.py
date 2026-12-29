import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tracer.common.recent import Recent
from tracer.common.settings import LiveConfig
from tracer.common.timeutil import parse_ts
from tracer.domain.base import SourceOutcome
from tracer.gateway.adapters.base import ReadQuery
from tracer.gateway.adapters.bundle import MAX_FILE_BYTES, BundleAdapter, load_mappings
from tracer.gateway.adapters.rows import BrokenLayout, index_rows
from tracer.gateway.collect import CollectionError, collect
from tracer.gateway.sanitise import pii
from tracer.gateway.snapshot import Snapshots

CUTOFF = parse_ts("2026-07-14T03:00:00Z")
MAPPINGS = Path("config/source_mappings")


def source(root: Path, tasks: int, files: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    runs = [
        {
            "run_id": f"r{n}",
            "pipeline": f"p{n % 50}",
            "task": f"t{n}",
            "status": "failed" if n == tasks - 1 else "success",
            "attempt": 1,
            "environment": "production",
            "started_at": "2026-07-14T02:00:00Z",
            "ended_at": "2026-07-14T02:05:00Z",
        }
        for n in range(tasks)
    ]
    edges = [
        {
            "from": f"t{n}",
            "to": f"t{(n * 7 + 1) % tasks}",
            "kind": "data",
            "verified": True,
            "observed_at": "2026-07-10T00:00:00Z",
        }
        for n in range(tasks)
    ]
    (root / "pipeline_runs.json").write_text(json.dumps({"runs": runs}))
    (root / "lineage.json").write_text(json.dumps({"edges": edges}))
    for name, content in (files or {}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return root


def live(tmp_path: Path, folder: Path, **limits: int) -> LiveConfig:
    return LiveConfig(
        sources={"orders": folder},
        source_environments={"orders": "production"},
        snapshots=tmp_path / "snapshots",
        **limits,
    )


def scope(task: str = "t0") -> dict[str, Any]:
    return {
        "live": True,
        "project": "orders",
        "environment": "production",
        "alert": {
            "fired_at": "2026-07-14T03:00:00Z",
            "rule": "task_failed",
            "resource": {"name": task, "type": "task"},
            "environment": "production",
        },
    }


def ask(folder: Path, capability: str, name: str, limit: int = 40, collected: bool = True) -> Any:
    adapter = BundleAdapter(folder, load_mappings(MAPPINGS), collected=collected)
    query = ReadQuery(
        capability, {"name": name, "type": "task"}, CUTOFF - timedelta(days=7), CUTOFF, CUTOFF, limit
    )
    return adapter.read(query)


def test_every_row_is_found_by_its_place_in_the_file(tmp_path: Path) -> None:
    rows: list[Any] = [
        {"n": "é", "at": {"x": "一"}},
        "text",
        {"n": 'b\n\\"'},
        5,
        {"n": "é", "at": {"x": "z"}},
    ]
    for indent in (None, 2):
        path = tmp_path / f"{indent}.json"
        path.write_text(
            json.dumps({"rows": [1], "other": rows, "rows ": 0}, ensure_ascii=False, indent=indent)
        )
        index = index_rows(path, path.read_text(), "other", False, ["n", "at.x"], lambda _: set())
        assert [row for _, row in index.rows(range(index.count))] == rows
        assert index.named(["n"], {"é"}) == [0, 4] and index.named(["at.x"], {"z", "一"}) == [0, 4]
        assert index.broken == [1, 3]
    path = tmp_path / "twice.json"
    path.write_text('{"rows": [{"n": "early"}], "rows": [{"n": "late"}]}')
    index = index_rows(path, path.read_text(), "rows", False, ["n"], lambda _: set())
    assert [row for _, row in index.rows(range(index.count))] == json.loads(path.read_text())["rows"]
    lines = tmp_path / "rows.jsonl"
    lines.write_text('{"n": "é"}\n\nnot json\r\n{"n": "é", "m": 1}')
    index = index_rows(lines, lines.read_bytes().decode(), None, True, ["n"], lambda _: set())
    assert [row for _, row in index.rows(range(index.count))] == [{"n": "é"}, None, {"n": "é", "m": 1}]
    with pytest.raises(BrokenLayout):
        index_rows(path, path.read_text(), "missing", False, [], lambda _: set())


@pytest.mark.parametrize("over", [False, True])
def test_the_file_limit_holds_on_both_sides(tmp_path: Path, over: bool) -> None:
    folder = source(tmp_path / "source", 3, {f"notes/{n}.md": "x" for n in range(9 if over else 8)})
    config = live(tmp_path, folder, max_files=10)
    if not over:
        assert (collect(config, "run_1", scope()) / "manifest.json").is_file()
        return
    with pytest.raises(CollectionError, match="more than 10 files or 50000000 bytes"):
        collect(config, "run_1", scope())
    assert not (tmp_path / "snapshots" / "run_1").exists()


@pytest.mark.parametrize("over", [False, True])
def test_the_byte_limit_holds_on_both_sides(tmp_path: Path, over: bool) -> None:
    folder = source(tmp_path / "source", 3)
    held = sum(p.stat().st_size for p in folder.iterdir())
    config = live(tmp_path, folder, max_bytes=held - (1 if over else 0))
    if not over:
        assert (collect(config, "run_1", scope()) / "manifest.json").is_file()
        return
    with pytest.raises(CollectionError, match=f"{held - 1} bytes"):
        collect(config, "run_1", scope())


def test_the_shipped_limits_are_unchanged() -> None:
    assert (LiveConfig().max_files, LiveConfig().max_bytes) == (2000, 50_000_000)


def test_a_large_project_is_collected_and_every_record_stays_reachable(tmp_path: Path) -> None:
    folder = source(tmp_path / "source", 40_000)
    snapshot = collect(live(tmp_path, folder), "run_1", scope("t39999"))
    largest = max(p.stat().st_size for p in snapshot.iterdir())
    assert largest > MAX_FILE_BYTES // 2
    found = ask(snapshot, "runs.list", "t39999")
    assert found.outcome in (SourceOutcome.ok, SourceOutcome.partial)
    assert [r.fields["run_id"] for r in found.records] == ["r39999"]
    ends = {(r.fields["from"], r.fields["to"]) for r in ask(snapshot, "lineage.list", "t39999").records}
    assert ("t39999", f"t{(39999 * 7 + 1) % 40000}") in ends


def test_a_large_answer_is_paged_and_says_so(tmp_path: Path) -> None:
    folder = source(tmp_path / "source", 100)
    edges = [
        {
            "from": "hub",
            "to": f"t{n}",
            "kind": "data",
            "verified": True,
            "observed_at": "2026-07-10T00:00:00Z",
        }
        for n in range(100)
    ]
    (folder / "lineage.json").write_text(json.dumps({"edges": edges}))
    found = ask(collect(live(tmp_path, folder), "run_1", scope()), "lineage.list", "hub")
    assert found.outcome is SourceOutcome.pagination_incomplete
    assert len(found.records) == 40 and found.truncated and found.next_offset == 40


def test_unchanged_files_are_shared_between_snapshots_and_changed_ones_are_not(tmp_path: Path) -> None:
    folder = source(tmp_path / "source", 200)
    config = live(tmp_path, folder)
    first = collect(config, "run_1", scope())
    lineage = json.loads((folder / "lineage.json").read_text())
    lineage["edges"].append({**lineage["edges"][0], "to": "added"})
    (folder / "lineage.json").write_text(json.dumps(lineage))
    second = collect(config, "run_2", scope())
    record = json.loads((second / "collection.json").read_text())
    assert record["shared_files"] >= 1
    assert (first / "pipeline_runs.json").samefile(second / "pipeline_runs.json")
    assert not (first / "lineage.json").samefile(second / "lineage.json")
    assert (first / "lineage.json").read_text() != (second / "lineage.json").read_text()
    shutil.rmtree(first)
    assert [r.fields["run_id"] for r in ask(second, "runs.list", "t0").records] == ["r0"]


def rewrite(path: Path, text: str) -> None:
    path.chmod(0o600)
    path.write_text(text)


def test_a_changed_earlier_snapshot_is_never_shared(tmp_path: Path) -> None:
    folder = source(tmp_path / "source", 200)
    config = live(tmp_path, folder)
    first = collect(config, "run_1", scope())
    altered = (first / "pipeline_runs.json").read_text().replace("success", "skipped")
    rewrite(first / "pipeline_runs.json", altered)
    second = collect(config, "run_2", scope())
    assert not (first / "pipeline_runs.json").samefile(second / "pipeline_runs.json")
    assert "skipped" not in (second / "pipeline_runs.json").read_text()


def test_a_change_to_a_shared_file_is_noticed_in_every_snapshot(tmp_path: Path) -> None:
    config = live(tmp_path, source(tmp_path / "source", 200))
    folders = [collect(config, f"run_{n}", scope()) for n in (1, 2)]
    snapshots = Snapshots()
    before = [snapshots.digest(f) for f in folders]
    assert before == [snapshots.digest(f) for f in folders]
    rewrite(folders[0] / "pipeline_runs.json", "{}")
    assert all(old != snapshots.digest(f) for old, f in zip(before, folders, strict=True))


def test_another_projects_snapshot_is_never_shared(tmp_path: Path) -> None:
    config = live(tmp_path, source(tmp_path / "source", 200))
    config.sources["billing"] = source(tmp_path / "billing", 200)
    config.source_environments["billing"] = "production"
    first = collect(config, "run_1", scope())
    second = collect(config, "run_2", {**scope(), "project": "billing"})
    assert json.loads((second / "collection.json").read_text())["shared_files"] == 0
    assert not (first / "pipeline_runs.json").samefile(second / "pipeline_runs.json")


def test_kept_answers_are_bounded() -> None:
    kept: Recent[int, list[int]] = Recent(10, len)
    for number in range(6):
        kept.put(number, [0] * 3)
        kept.get(3)
    assert kept.total <= 10 and kept.get(0) is None and kept.get(3) is not None and kept.get(5) is not None
    kept.put(9, [0] * 50)
    assert len(kept) == 1
    kept.put(9, [0])
    kept.drop(9)
    assert (kept.total, len(kept)) == (0, 0)


def test_the_masking_model_is_loaded_once_for_all_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    loads = []

    def slow_engine(**_: Any) -> object:
        loads.append(1)
        time.sleep(0.05)
        return object()

    provider = SimpleNamespace(create_engine=lambda: None)
    monkeypatch.setattr("presidio_analyzer.nlp_engine.NlpEngineProvider", lambda **_: provider)
    monkeypatch.setattr("presidio_analyzer.AnalyzerEngine", slow_engine)
    pii.loaded_analyzer.cache_clear()
    try:
        with ThreadPoolExecutor(8) as pool:
            found = list(pool.map(lambda _: pii.analyzer(), range(8)))
    finally:
        pii.loaded_analyzer.cache_clear()
    assert len(loads) == 1 and len({id(engine) for engine in found}) == 1

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from eval.export_check import check_export
from eval.run_bundle import export_run
from tests.helpers import make_settings
from tests.test_review import published
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer


async def test_exported_run_passes_the_smoke_check(
    tmp_path: Path, api_db: Engine, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    content: dict[str, Any] = await published(tmp_path, migrator_engine, gateway_db, worker_db)
    ensure_reviewer(api_db, "rita", "correct horse", "reviewer")
    with TestClient(
        create_app(make_settings(tmp_path), api_db), base_url="http://testserver/api/v1"
    ) as client:
        assert (
            client.post("/auth/login", json={"username": "rita", "password": "correct horse"}).status_code
            == 200
        )
        incident = str(content["identity"]["incident_id"])
        folder = export_run(client, tmp_path / "out", {"incident": incident, "package": content})
    assert check_export(folder) == []
    html = (folder / "report.html").read_text()
    assert all(f'id="{claim["claim_id"]}"' in html for claim in content["diagnosis"]["claims"])
    (folder / "report.html").write_text(html.replace("</body>", '<a href="#C99">C99</a></body>'))
    assert check_export(folder) == ["report.html: links with no target C99"]
    (folder / "report.html").write_text(html)
    package = json.loads((folder / "package.json").read_text())
    package["recommendation"]["status"] = "applied"
    package["identity"].pop("run_id")
    (folder / "package.json").write_text(json.dumps(package))
    (folder / "trace.ndjson").write_text('{"seq": 1}\n')
    problems = "\n".join(check_export(folder))
    assert "run_id" in problems and "marked applied" in problems and "trace.ndjson line 1" in problems
    (folder / "usage.json").unlink()
    assert check_export(folder) == [f"{folder.name}: missing usage.json"]

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from eval.run_bundle import export_run, run_bundle


def result() -> dict[str, Any]:
    return {
        "incident": "INC-01EXAMPLE",
        "package": {"identity": {"incident_id": "INC-01EXAMPLE", "run_id": "run_01EXAMPLE", "revision": 2}},
    }


def test_export_keeps_revision_trace_and_usage_together(tmp_path: Path) -> None:
    responses = {
        "/incidents/INC-01EXAMPLE/packages/2/report.html": "<h1>Review</h1>",
        "/runs/run_01EXAMPLE/usage": '{"calls": 1}',
        "/runs/run_01EXAMPLE/trace": '{"seq": 1}\n',
    }

    def serve(req: httpx.Request) -> httpx.Response:
        assert req.method == "GET"
        return httpx.Response(200, text=responses[req.url.path])

    with httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(serve)) as client:
        folder = export_run(client, tmp_path, result())
        assert json.loads((folder / "package.json").read_bytes()) == result()["package"]
        assert (folder / "report.html").read_text() == "<h1>Review</h1>"
        assert json.loads((folder / "usage.json").read_bytes()) == {"calls": 1}
        assert json.loads((folder / "trace.ndjson").read_bytes()) == {"seq": 1}
        with pytest.raises(FileExistsError):
            export_run(client, tmp_path, result())


def test_export_rejects_invalid_run_before_fetch(tmp_path: Path) -> None:
    case = result()
    case["package"]["identity"]["run_id"] = "../other"
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as client,
        pytest.raises(ValueError, match="Invalid run identity"),
    ):
        export_run(client, tmp_path, case)
    assert not list(tmp_path.iterdir())


def test_worker_failure_reported_separately_from_timeout() -> None:
    def serve(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"incident_id": "INC-01EXAMPLE", "status": "failed"})

    with (
        httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(serve)) as client,
        pytest.raises(RuntimeError, match="failed before"),
    ):
        run_bundle(client, {}, "fixture", 10)

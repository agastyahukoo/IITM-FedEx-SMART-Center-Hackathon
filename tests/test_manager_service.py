import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine

from tests.fakes import FakeOllama
from tests.helpers import make_settings
from tracer.manager.app import create_app
from tracer.manager.browse import Browser, parse_hf_search, parse_library_search, parse_library_tags
from tracer.manager.probe import Completed

TOKEN = {"x-tracer-internal": "dev-internal-token", "x-tracer-user": "ada"}
GPU = Completed(0, "NVIDIA GeForce RTX 4070, 12282, 11190\n", "")
AMPLE = SimpleNamespace(total=500 * 10**9, used=100 * 10**9, free=400 * 10**9)
TIGHT = SimpleNamespace(total=500 * 10**9, used=499 * 10**9, free=10**9)
QWEN = "qwen3:8b-q4_K_M"


class Rig:
    def __init__(self, tmp_path: Path, engine: Engine, disk: Any = AMPLE, **settings: Any) -> None:
        self.ollama = FakeOllama()
        self.hub = httpx.MockTransport(self.hub_handler)
        config = make_settings(tmp_path, **settings)
        config.manager.model_dir = tmp_path
        app = create_app(
            config, engine, self.ollama.admin(), Browser("", self.hub), lambda argv: GPU, lambda path: disk
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://models")

    def hub_handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "huggingface.co" and request.url.path == "/api/models":
            return httpx.Response(200, json=[{"id": "acme/tiny-GGUF", "downloads": 10, "likes": 2}])
        if request.url.host == "huggingface.co":
            return httpx.Response(
                200,
                json={
                    "siblings": [
                        {"rfilename": "tiny-Q4_K_M.gguf", "size": 2_000_000_000},
                        {"rfilename": "README.md"},
                    ]
                },
            )
        return httpx.Response(200, text='<a href="/library/llama3.2">x</a><a href="/library/llama3.2">y</a>')

    async def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        return await self.client.request(method, path, headers=TOKEN, **kwargs)

    async def install_and_verify(self, name: str = QWEN) -> dict[str, Any]:
        started = (await self.call("POST", "/downloads", json={"name": name})).json()
        await self.wait_download(started["download_id"])
        job = (await self.call("POST", "/verifications", json={"name": name})).json()
        return await self.wait_verification(job["verification_id"])

    async def wait_download(self, download_id: str) -> None:
        async with self.client.stream("GET", f"/downloads/{download_id}/events", headers=TOKEN) as stream:
            async for _ in stream.aiter_lines():
                pass

    async def wait_verification(self, job_id: str) -> dict[str, Any]:
        for _ in range(200):
            job = (await self.call("GET", f"/verifications/{job_id}")).json()
            if job["state"] != "running":
                return job
            await asyncio.sleep(0.02)
        raise AssertionError("verification did not finish")


@pytest.fixture
def rig(tmp_path: Path, models_db: Engine) -> Rig:
    return Rig(tmp_path, models_db)


async def test_every_route_needs_the_internal_token(rig: Rig) -> None:
    for path in ("/status", "/hardware", "/catalogue", "/installed", "/active", "/downloads"):
        assert (await rig.client.get(path)).status_code == 401
        assert (await rig.client.get(path, headers={"x-tracer-internal": "wrong"})).status_code == 401


async def test_hardware_catalogue_and_recommendations_use_the_probe(rig: Rig) -> None:
    hardware = (await rig.call("GET", "/hardware")).json()
    assert hardware["gpus"][0]["name"] == "NVIDIA GeForce RTX 4070" and "GPU" in hardware["verdict"]["text"]
    assert hardware["disk_free_gb"] == 400.0
    catalogue = (await rig.call("GET", "/catalogue")).json()
    assert catalogue["recommendations"]["best"] and len(catalogue["models"]) >= 6
    assert all(m["licence"] and m["fit"]["explanation"] for m in catalogue["models"])


async def test_no_model_is_recommended_when_the_disk_cannot_hold_it(
    tmp_path: Path, models_db: Engine
) -> None:
    rig = Rig(tmp_path, models_db, disk=TIGHT)
    hardware = (await rig.call("GET", "/hardware")).json()
    assert hardware["disk_free_gb"] == 1.0
    catalogue = (await rig.call("GET", "/catalogue")).json()
    assert catalogue["recommendations"]["best"] is None
    assert not any(m["fit"]["disk_ok"] for m in catalogue["models"] if m["size_gb"] > 1)


async def test_download_streams_progress_and_installs(rig: Rig) -> None:
    started = (await rig.call("POST", "/downloads", json={"name": QWEN})).json()
    events = []
    async with rig.client.stream(
        "GET", f"/downloads/{started['download_id']}/events", headers=TOKEN
    ) as stream:
        async for line in stream.aiter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    assert events[-1]["state"] == "complete" and events[-1]["percent"] == 100.0
    assert all(e["total_bytes"] in (0, 1000) for e in events)
    assert QWEN in rig.ollama.installed


async def test_a_second_download_is_refused_while_one_runs(rig: Rig) -> None:
    rig.ollama.pause_s = 0.2
    first = await rig.call("POST", "/downloads", json={"name": QWEN})
    second = await rig.call("POST", "/downloads", json={"name": "qwen3:4b-q4_K_M"})
    again = await rig.call("POST", "/downloads", json={"name": QWEN})
    assert second.status_code == 409 and again.json()["download_id"] == first.json()["download_id"]
    await rig.call("POST", f"/downloads/{first.json()['download_id']}/cancel")


async def test_cancel_stops_a_running_download(rig: Rig) -> None:
    rig.ollama.pause_s = 0.5
    started = (await rig.call("POST", "/downloads", json={"name": QWEN})).json()
    cancelled = (await rig.call("POST", f"/downloads/{started['download_id']}/cancel")).json()
    assert cancelled["state"] == "cancelled"
    listing = (await rig.call("GET", "/downloads")).json()
    assert listing[0]["state"] == "cancelled"


async def test_failed_pull_gives_a_plain_reason(rig: Rig) -> None:
    rig.ollama.pull_events = [{"error": "pull model manifest: file does not exist"}]
    started = (await rig.call("POST", "/downloads", json={"name": "nope:1b"})).json()
    await rig.wait_download(started["download_id"])
    job = (await rig.call("GET", "/downloads")).json()[0]
    assert job["state"] == "failed" and "does not have a model" in job["error"]


async def test_activation_is_refused_until_the_model_passes_verification(rig: Rig) -> None:
    started = (await rig.call("POST", "/downloads", json={"name": QWEN})).json()
    await rig.wait_download(started["download_id"])
    refused = await rig.call("POST", "/active", json={"name": QWEN})
    assert refused.status_code == 409 and "verification" in refused.json()["detail"]
    missing = await rig.call("POST", "/active", json={"name": "ghost:1b"})
    assert missing.status_code == 404


async def test_verification_checks_response_schema_digest_and_speed(rig: Rig) -> None:
    result = await rig.install_and_verify()
    assert result["state"] == "done" and result["result"]["passed"] is True
    checks = {c["check_id"]: c["passed"] for c in result["result"]["checks"]}
    assert checks == {"responds": True, "structured": True, "digest": True}
    assert result["result"]["tokens_per_second"] == 30.0
    assert result["result"]["digest"].startswith("sha256:")


async def test_invalid_structured_output_blocks_activation(rig: Rig) -> None:
    rig.ollama.structured_reply = '{"claims": "not a list"}'
    result = await rig.install_and_verify()
    assert result["result"]["passed"] is False
    failed = next(c for c in result["result"]["checks"] if c["check_id"] == "structured")
    assert not failed["passed"] and "schema" in failed["detail"]
    refused = await rig.call("POST", "/active", json={"name": QWEN})
    assert refused.status_code == 409


async def test_activation_creates_a_profile_with_name_and_digest(rig: Rig) -> None:
    verified = await rig.install_and_verify()
    activated = (await rig.call("POST", "/active", json={"name": QWEN})).json()["active"]
    assert activated["name"] == QWEN and activated["digest"] == verified["result"]["digest"]
    assert activated["family"] == "Qwen" and activated["licence"] == "Apache-2.0"
    assert (await rig.call("GET", "/active")).json()["active"]["profile_id"] == activated["profile_id"]
    listing = (await rig.call("GET", "/installed")).json()
    assert listing[0]["active"] and listing[0]["verification"]["passed"]


async def test_a_changed_model_needs_a_new_verification(rig: Rig) -> None:
    await rig.install_and_verify()
    rig.ollama.installed[QWEN] = "sha256:" + "f" * 64
    refused = await rig.call("POST", "/active", json={"name": QWEN})
    assert refused.status_code == 409


async def test_the_active_model_cannot_be_deleted(rig: Rig) -> None:
    await rig.install_and_verify()
    await rig.call("POST", "/active", json={"name": QWEN})
    assert (await rig.call("DELETE", "/installed", params={"name": QWEN})).status_code == 409
    other = "qwen3:4b-q4_K_M"
    rig.ollama.installed[other] = "sha256:" + "a" * 64
    assert (await rig.call("DELETE", "/installed", params={"name": other})).status_code == 200
    assert other in rig.ollama.deleted


async def test_a_loaded_model_shows_its_memory_and_can_be_ejected(rig: Rig) -> None:
    await rig.install_and_verify()
    await rig.call("POST", "/active", json={"name": QWEN})
    assert (await rig.call("GET", "/installed")).json()[0]["loaded"] is None
    rig.ollama.loaded = [QWEN]
    held = (await rig.call("GET", "/installed")).json()[0]["loaded"]
    assert held == {"size_bytes": 6_000_000_000, "gpu_share": 0.75}
    for _ in range(2):
        done = await rig.call("POST", "/installed/eject", json={"name": QWEN})
        assert done.json() == {"ejected": QWEN, "freed": True}
    assert (await rig.call("GET", "/installed")).json()[0]["loaded"] is None
    assert (await rig.call("GET", "/active")).json()["active"]["name"] == QWEN


async def test_invalid_model_names_are_rejected(rig: Rig) -> None:
    for name in ("", "a b", "x;rm -rf", "../etc", "a" * 300):
        assert (await rig.call("POST", "/downloads", json={"name": name})).status_code == 422


async def test_evaluation_lock_rejects_every_change(tmp_path: Path, models_db: Engine) -> None:
    rig = Rig(tmp_path, models_db, eval_lock=True, model={"digest": "sha256:pinned"})
    attempts = [
        ("POST", "/downloads", {"json": {"name": QWEN}}),
        ("POST", "/downloads/x/cancel", {}),
        ("POST", "/verifications", {"json": {"name": QWEN}}),
        ("POST", "/active", {"json": {"name": QWEN}}),
        ("DELETE", "/installed", {"params": {"name": QWEN}}),
        ("POST", "/installed/eject", {"json": {"name": QWEN}}),
    ]
    for method, path, kwargs in attempts:
        response = await rig.call(method, path, **kwargs)
        assert response.status_code == 423, (method, path)
    assert (await rig.call("GET", "/status")).json()["locked"] is True
    assert (await rig.call("GET", "/catalogue")).status_code == 200


async def test_eval_lock_needs_a_preset_digest(tmp_path: Path, models_db: Engine) -> None:
    rig = Rig(tmp_path, models_db, eval_lock=True)
    assert (await rig.call("GET", "/status")).json()["locked"] is False


async def test_offline_blocks_downloads_and_browsing_but_not_local_work(
    tmp_path: Path, models_db: Engine
) -> None:
    rig = Rig(tmp_path, models_db, offline=True)
    assert (await rig.call("POST", "/downloads", json={"name": QWEN})).status_code == 409
    assert (await rig.call("GET", "/browse", params={"source": "ollama", "q": "llama"})).status_code == 409
    assert (await rig.call("GET", "/installed")).status_code == 200
    rig.ollama.installed[QWEN] = "sha256:" + "b" * 64
    job = (await rig.call("POST", "/verifications", json={"name": QWEN})).json()
    assert (await rig.wait_verification(job["verification_id"]))["state"] == "done"


async def test_browse_is_labelled_unverified_and_estimates_fit(rig: Rig) -> None:
    found = (await rig.call("GET", "/browse", params={"source": "huggingface", "q": "tiny"})).json()
    assert found["verified"] is False and found["items"][0]["repo"] == "acme/tiny-GGUF"
    variants = (
        await rig.call("GET", "/browse/variants", params={"source": "huggingface", "ref": "acme/tiny-GGUF"})
    ).json()
    item = variants["items"][0]
    assert item["name"] == "hf.co/acme/tiny-GGUF:Q4_K_M" and item["fit"]["verdict"] == "gpu"
    library = (await rig.call("GET", "/browse", params={"source": "ollama", "q": "llama"})).json()
    assert [i["name"] for i in library["items"]] == ["llama3.2"]
    assert library["items"][0]["fits"] is None


def test_a_library_page_gives_what_a_list_can_be_narrowed_by() -> None:
    page = """<a href="/library/qwen9" class="x"><span class="t" title="Updated December 15, 2026">2w</span>
      <span class="c">tools</span><p class="p">Alibaba&#39;s open model.</p>
      <span title="10,007,466 downloads"><span >10M</span></span><span class="s">4b</span><span class="s">270m</span></a>
      <a href="/library/hosted"><span class="s">cloud</span></a>
      <a href="/library/bare">bare</a>"""
    full, bare = parse_library_search(page)
    assert (full["downloads"], full["updated"], full["abilities"]) == (10_007_466, "2026-12-15", ["tools"])
    assert full["parameters_b"] == [4.0, 0.27] and full["summary"] == "Alibaba's open model."
    assert bare["name"] == "bare" and bare["downloads"] is None and bare["parameters_b"] == []
    found = parse_hf_search(
        [
            {"id": "acme/x-GGUF", "gguf": {"total": 8_190_000_000}},
            {"id": "acme/y", "gguf": None},
            {"id": "acme/Q4-35B-A3B-GGUF", "gguf": {"total": 30_000_000}},
        ]
    )
    assert [f["parameters_b"] for f in found] == [[8.19], [], [35.0]]


def test_each_version_has_its_own_size_however_far_from_its_name() -> None:
    def row(tag: str, size: str) -> str:
        return f'<a href="/library/q:{tag}">q</a>{"<i>" * 400}<b>{size}</b><a href="/library/q:{tag}">q</a>'

    tags = parse_library_tags("q", row("8b", "5.2GB") + row("cloud", "") + row("small", "512MB"))
    assert [(t["tag"], t["size_gb"]) for t in tags] == [("8b", 5.2), ("cloud", None), ("small", 0.5)]


async def test_fit_endpoint_explains_the_estimate(rig: Rig) -> None:
    result = (await rig.call("GET", "/fit", params={"size_gb": 40})).json()
    assert result["verdict"] == "wont_fit" and "Needs about" in result["explanation"]

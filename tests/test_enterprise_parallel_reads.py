import asyncio
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, text

from eval.inprocess import ROOT, CaseRun, Engines, Runner, settings_for
from tests.helpers import CUTOFF, Case, make_case, make_settings
from tests.test_reproducible import comparable
from tracer.common.ids import new_attempt_id
from tracer.common.settings import Settings
from tracer.domain.base import SourceOutcome
from tracer.domain.evidence import GatewayRequest, GatewayResponse, ReadCost, SourceStatus, TimeWindow
from tracer.gateway.adapters.base import AdapterResult, RawRecord, ReadQuery
from tracer.worker import gateway_client

VARYING = re.compile(r"\b(?:INC-|run_|att_|rh_)\w+")


class Slow:
    def __init__(self, seconds: float, failing: set[int] | None = None) -> None:
        self.seconds, self.failing = seconds, failing or set()
        self.lock = threading.Lock()
        self.active = self.most = self.reads = 0

    def read(self, query: ReadQuery) -> AdapterResult:
        with self.lock:
            self.active += 1
            self.reads += 1
            self.most = max(self.most, self.active)
        time.sleep(self.seconds)
        with self.lock:
            self.active -= 1
        if query.limit in self.failing:
            raise OSError("connection reset")
        record = RawRecord(
            source_type="alert",
            locator={"file": "alerts.json", "index": query.limit},
            fields={"alert_id": f"a{query.limit}"},
            allow=["alert_id"],
            text_fields=[],
            origin_key=f"alert:{query.limit}",
            event_time=CUTOFF,
        )
        return AdapterResult(SourceOutcome.ok, records=[record])


def slow_case(
    tmp_path: Path, migrator: Engine, gateway: Engine, adapter: Slow, **budget: Any
) -> tuple[Case, list[dict[str, Any]]]:
    settings = make_settings(tmp_path)
    settings = settings.model_copy(update={"budget": settings.budget.model_copy(update=budget)})
    case = make_case(tmp_path, "golden", migrator, gateway, settings, adapter_factory=lambda _: adapter)
    return case, [question(case, limit) for limit in range(1, 13)]


def question(case: Case, limit: int) -> dict[str, Any]:
    return {
        "incident_id": case.incident_id,
        "run_id": case.run_id,
        "attempt_id": new_attempt_id(),
        "capability": "alert.get",
        "resource_handle": case.handles["alert stream"].handle,
        "limit": limit,
    }


def attempts(engine: Engine, run_id: str) -> list[tuple[str, int]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("select outcome, physical from attempts where run_id = :r order by created_at"),
            {"r": run_id},
        )
        return [(row[0], row[1]) for row in rows]


def told(run: CaseRun) -> list[str]:
    lines = []
    for event in run.events:
        payload = {k: v for k, v in event["payload"].items() if k != "duration_ms"}
        payload.get("detail", {}).pop("fingerprint", None)
        lines.append(VARYING.sub("ID", json.dumps([event["type"], event["stage"], payload], sort_keys=True)))
    return lines


@pytest.mark.parametrize("label", ["golden", "golden_documented", "a5_injection", "dq_missing", "coincident"])
def test_serial_and_concurrent_reads_give_the_same_package_and_trace(
    label: str, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    engines = Engines(migrator_engine, gateway_db, worker_db)
    settings = settings_for(ROOT / "eval/cases", tmp_path)
    alone = settings.model_copy(update={"budget": settings.budget.model_copy(update={"in_flight": 1})})
    serial = asyncio.run(Runner(engines, alone).run(label))
    concurrent = asyncio.run(Runner(engines, settings).run(label))
    assert settings.budget.in_flight > 1
    assert comparable(serial.package) == comparable(concurrent.package)
    assert told(serial) == told(concurrent)
    assert [e["id"] for e in serial.package["evidence"]["records"] if "id" in e] == [
        e["id"] for e in concurrent.package["evidence"]["records"] if "id" in e
    ]


async def test_independent_reads_overlap_up_to_the_limit_and_keep_their_order(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    adapter = Slow(0.1)
    case, questions = slow_case(tmp_path, migrator_engine, gateway_db, adapter)
    began = time.monotonic()
    assert await case.service.prepare(questions) == 12
    answers = [await case.service.read({**q, "attempt_id": new_attempt_id()}) for q in questions]
    assert time.monotonic() - began < 12 * 0.1
    assert 1 < adapter.most <= case.service.settings.budget.in_flight
    assert adapter.reads == 12 and case.service.ready == {} and case.service.outstanding == {}
    numbers = [int(a.records[0].evidence_id.removeprefix("E")) for a in answers]
    assert numbers == sorted(numbers) and len(set(numbers)) == 12
    assert attempts(migrator_engine, case.run_id) == [("ok", 1)] * 12


async def test_the_budget_is_reserved_before_reads_are_sent(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    adapter = Slow(0.01)
    case, questions = slow_case(tmp_path, migrator_engine, gateway_db, adapter, source_attempts=12)
    started = await asyncio.gather(case.service.prepare(questions[:6]), case.service.prepare(questions[6:]))
    assert sum(started) <= 4
    outcomes = [(await case.service.read(q)).source_status.outcome for q in questions]
    assert outcomes == [SourceOutcome.ok] * 12
    more = await case.service.read(question(case, 15))
    assert more.source_status.outcome is SourceOutcome.denied
    assert adapter.reads == sum(physical for _, physical in attempts(migrator_engine, case.run_id)) == 12


async def test_a_failed_read_is_charged_once_and_leaves_the_others_alone(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    adapter = Slow(0.01, failing={3})
    case, questions = slow_case(tmp_path, migrator_engine, gateway_db, adapter)
    await case.service.prepare(questions[:5])
    outcomes = [(await case.service.read(q)).source_status.outcome.value for q in questions[:5]]
    assert outcomes == ["ok", "ok", "unavailable", "ok", "ok"]
    assert adapter.reads == 5 and attempts(migrator_engine, case.run_id) == [(o, 1) for o in outcomes]
    adapter.failing.clear()
    assert (await case.service.read(question(case, 3))).source_status.outcome is SourceOutcome.ok
    assert (await case.service.read(question(case, 2))).cost.cache_hit
    assert adapter.reads == 6


async def test_reads_that_were_started_and_never_asked_for_still_count(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    adapter = Slow(0.01)
    case, questions = slow_case(tmp_path, migrator_engine, gateway_db, adapter)
    await case.service.prepare(questions[:3])
    await case.service.read(questions[0])
    await case.service.prepare(questions[3:5])
    assert attempts(migrator_engine, case.run_id) == [("ok", 1), ("unused", 1), ("unused", 1)]
    assert case.service.outstanding == {case.run_id: 2}
    for held in case.service.ready.values():
        held.started -= 1000
    case.service.forget_stale()
    assert case.service.ready == {} and case.service.outstanding == {}


async def test_a_gateway_that_restarts_is_asked_again_with_the_same_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["attempt_id"])
        if len(asked) == 1:
            raise httpx.RemoteProtocolError("server disconnected", request=request)
        if len(asked) == 2:
            raise httpx.ConnectError("connection refused", request=request)
        if len(asked) == 3:
            return httpx.Response(503)
        found = GatewayResponse(
            source_status=SourceStatus(capability="alert.get", outcome=SourceOutcome.empty),
            cost=ReadCost(attempts=1),
        )
        return httpx.Response(200, json=found.model_dump(mode="json"))

    monkeypatch.setattr(gateway_client, "RETRY_S", 0.01)
    client = gateway_client.HttpGatewayClient(Settings(), httpx.MockTransport(answer))
    request = GatewayRequest(
        incident_id="i", run_id="r", attempt_id="att_1", capability="alert.get", resource_handle="h"
    )
    assert (await client.read(request)).source_status.outcome is SourceOutcome.empty
    assert asked == ["att_1"] * 4
    asked.clear()
    client.reconnect_s = 0
    lost = await client.read(request)
    assert lost.source_status.outcome is SourceOutcome.unavailable and len(asked) == 1
    await client.close()


async def test_reads_outside_the_scope_are_never_started_ahead(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    adapter = Slow(0)
    case, questions = slow_case(tmp_path, migrator_engine, gateway_db, adapter)
    late = TimeWindow(start=CUTOFF, end=CUTOFF.replace(year=CUTOFF.year + 1)).model_dump(mode="json")
    refused = [
        {**questions[0], "incident_id": "INC-other"},
        {**questions[1], "resource_handle": "rh_unknown"},
        {**questions[2], "time_window": late},
        {**questions[3], "parameters": {"url": "http://evil.example"}},
        {**questions[4], "capability": "table.write"},
        {**questions[5], "surprise": True},
    ]
    assert await case.service.prepare(refused) == 0
    assert await case.service.prepare([questions[0], {**questions[1], "run_id": "run_other"}]) == 0
    assert adapter.reads == 0

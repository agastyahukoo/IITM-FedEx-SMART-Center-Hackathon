"""Notifications: what is left by a run, what is sent, and when sending stops."""

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, text

from tests.helpers import make_settings
from tests.test_manager_service import TOKEN
from tests.test_worker_e2e import run_case
from tracer.manager.app import create_app
from tracer.manager.notify import MOST_ATTEMPTS, Notifier
from tracer.worker.notices import leave_notices

SLACK = "https://hooks.slack.com/services/T0/B0/synthetic"
HOOK = "https://tickets.example.com/hook"


class Post:
    """The far side: keeps what arrives and replies with the statuses it is given."""

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.got: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.got.append(request)
        status = self.statuses.pop(0) if self.statuses else 200
        if status == 0:
            raise httpx.ConnectError("no route")
        return httpx.Response(status)


@pytest.fixture(autouse=True)
def clean(migrator_engine: Engine) -> None:
    with migrator_engine.begin() as connection:
        for table in ("notices", "notify_channels", "allowed_domains"):
            connection.execute(text(f"delete from {table}"))


def notifier(tmp_path: Path, engine: Engine, post: Post, **settings: Any) -> Notifier:
    settings = {"connection_key": "a key for tests"} | settings
    return Notifier(engine, make_settings(tmp_path, **settings), httpx.MockTransport(post.handler))


def make_due(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("update notices set due_at = now() - interval '1 second' where status = 'waiting'")
        )


async def test_a_finished_run_leaves_one_note_for_each_channel_that_wants_it(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, models_db: Engine
) -> None:
    post = Post()
    it = notifier(tmp_path, models_db, post)
    it.add("slack", SLACK, "ada", allow_domain=True, detail=True)
    it.add("webhook", HOOK, "ada", allow_domain=True, project="some-other-project")
    content, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)
    run = content["identity"]["run_id"]
    assert [leave_notices(worker_db, run, "tok") for _ in range(2)] == [1, 1], "and the second adds nothing"
    with migrator_engine.connect() as connection:
        rows = connection.execute(text("select incident_id, body from notices")).all()
    assert [r[0] for r in rows] == [content["identity"]["incident_id"]]
    assert await it.send_next() is True and await it.send_next() is False
    sent = json.loads(post.got[0].content)
    assert str(post.got[0].url) == SLACK
    assert content["identity"]["incident_id"] in json.dumps(sent)
    assert content["observation"]["locations"]["first_failing_component"] in sent["text"]


async def test_a_message_says_no_more_than_the_channel_allows(tmp_path: Path, models_db: Engine) -> None:
    post = Post()
    it = notifier(tmp_path, models_db, post)
    for kind, address in (
        ("slack", SLACK),
        ("teams", "https://acme.webhook.office.com/x"),
        ("webhook", HOOK),
    ):
        for detail in (False, True):
            channel = it.add(kind, address, "ada", allow_domain=True, detail=detail)["channel_id"]
            assert it.try_out(channel) and await it.send_next()
    told = [("example_load" in r.content.decode()) for r in post.got]
    assert told == [False, True] * 3
    assert all(c["last"]["status"] == "sent" for c in it.listing())
    assert "synthetic" not in json.dumps(it.listing())


async def test_a_webhook_is_signed(tmp_path: Path, models_db: Engine) -> None:
    post = Post()
    it = notifier(tmp_path, models_db, post)
    made = it.add("webhook", HOOK, "ada", allow_domain=True)
    it.try_out(made["channel_id"])
    await it.send_next()
    request = post.got[0]
    signed = request.headers["x-tracer-timestamp"].encode() + b"." + request.content
    expected = hmac.new(made["signing_secret"].encode(), signed, hashlib.sha256).hexdigest()
    assert request.headers["x-tracer-signature"] == f"sha256={expected}"


@pytest.mark.parametrize(
    "statuses,sent,end",
    [([500, 0, 200], 3, "sent"), ([404], 1, "failed"), ([503] * 9, MOST_ATTEMPTS, "failed")],
)
async def test_sending_is_tried_again_only_when_that_can_help(
    statuses: list[int], sent: int, end: str, tmp_path: Path, models_db: Engine, migrator_engine: Engine
) -> None:
    post = Post(*statuses)
    it = notifier(tmp_path, models_db, post)
    it.try_out(it.add("slack", SLACK, "ada", allow_domain=True)["channel_id"])
    while await it.send_next():
        assert await it.send_next() is False, "the next attempt waits"
        make_due(migrator_engine)
    assert len(post.got) == sent and it.listing()[0]["last"]["status"] == end


async def test_a_domain_that_was_removed_gets_nothing(tmp_path: Path, models_db: Engine) -> None:
    post = Post()
    it = notifier(tmp_path, models_db, post)
    it.try_out(it.add("slack", SLACK, "ada", allow_domain=True)["channel_id"])
    it.domains.remove("hooks.slack.com", "ada")
    await it.send_next()
    last = it.listing()[0]["last"]
    assert post.got == [] and last["status"] == "failed" and "hooks.slack.com" in last["problem"]


async def test_the_service_checks_an_address_before_it_keeps_it(tmp_path: Path, models_db: Engine) -> None:
    app = create_app(make_settings(tmp_path, connection_key="a key for tests"), models_db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://models") as client:

        async def add(kind: str, address: str, **more: Any) -> httpx.Response:
            body = {"kind": kind, "address": address, **more}
            return await client.post("/notifications", json=body, headers=TOKEN)

        assert (await add("slack", "https://example.com/x")).status_code == 422
        assert (await add("webhook", "http://tickets.example.com/hook")).status_code == 422
        assert (await add("webhook", "https://169.254.169.254/latest", allow_domain=True)).status_code in {
            409,
            422,
        }
        assert (await add("webhook", HOOK)).status_code == 409
        made = (await add("webhook", HOOK, allow_domain=True)).json()
        assert made["signing_secret"] and made["channels"][0]["host"] == "tickets.example.com"
        channel = made["channel_id"]
        assert (await client.post(f"/notifications/{channel}/test", headers=TOKEN)).status_code == 200
        gone = await client.delete(f"/notifications/{channel}", headers=TOKEN)
        assert gone.json()["channels"] == []
        assert (await client.delete(f"/notifications/{channel}", headers=TOKEN)).status_code == 404

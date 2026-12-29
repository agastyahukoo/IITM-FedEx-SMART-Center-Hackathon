import base64
import hashlib
import hmac
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from eval.inprocess import own_database, role_url
from tests.connector_kit import toml_value
from tests.helpers import ROOT, make_settings
from tests.test_api_core import login
from tests.test_enterprise_production import production
from tracer.api.app import create_app
from tracer.api.channels import ChannelError, load_channels
from tracer.api.deps import ensure_reviewer
from tracer.common.production import problems
from tracer.common.timeutil import iso, utcnow
from tracer.db.tenant_access import AccessMap, configure

KEYS = {
    "pagerduty": "pagerduty-signing-key",
    "slack": "slack-signing-key",
    "teams": base64.b64encode(b"teams-signing-key").decode(),
}
TENANT = "00000000-0000-0000-0000-000000000001"
ROOM = "19:room@thread.tacv2"
CHANNELS: list[dict[str, Any]] = [
    {
        "name": "pager",
        "provider": "pagerduty",
        "project": "orders",
        "services": {"PORDERS": {"name": "load_sales", "type": "task"}},
    },
    {
        "name": "chat",
        "provider": "slack",
        "project": "orders",
        "team_id": "T0001",
        "app_id": "A0001",
        "channels": ["C0001"],
        "workspace": "example",
    },
    {"name": "rooms", "provider": "teams", "project": "orders", "tenant_id": TENANT, "channels": [ROOM]},
    {
        "name": "pager-other",
        "provider": "pagerduty",
        "project": "payroll",
        "services": {"PPAY": {"name": "pay_people", "type": "task"}},
    },
]


def registry(folder: Path, channels: list[dict[str, Any]] = CHANNELS, **more: Any) -> Path:
    blocks = []
    for channel in channels:
        secret = folder / f"{channel['name']}.key"
        secret.write_text(KEYS[channel["provider"]] + ("-other" if channel["name"] == "pager-other" else ""))
        row = {"environment": "production", "secret_files": [str(secret)], **channel, **more}
        blocks.append("[[channels]]\n" + "".join(f"{k} = {toml_value(v)}\n" for k, v in row.items()))
    path = folder / "intake.toml"
    path.write_text("\n".join(blocks))
    return path


def digest(key: str, body: bytes) -> bytes:
    return hmac.new(key.encode(), body, hashlib.sha256).digest()


@dataclass
class Sender:
    client: TestClient

    def pagerduty(
        self, key: str = KEYS["pagerduty"], channel: str = "pager", age_h: float = 0, **changes: Any
    ) -> httpx2.Response:
        when = iso(utcnow() - timedelta(hours=age_h))
        event = {
            "id": "evt-1",
            "event_type": "incident.triggered",
            "occurred_at": when,
            "data": {
                "id": "Q0001",
                "created_at": when,
                "html_url": "https://example.pagerduty.com/incidents/Q0001",
                "title": "load_sales failed, call priya.raman@example.com",
                "service": {"id": "PORDERS"},
            },
        }
        event |= {k: v for k, v in changes.items() if k in event}
        event["data"] = {**event["data"], **changes.get("incident", {})}  # type: ignore[dict-item]
        raw = json.dumps({"event": event}).encode()
        signature = f"v1={'0' * 64},v1={digest(key, raw).hex()}"
        return self.client.post(
            f"/api/v1/intake/{channel}", content=raw, headers={"x-pagerduty-signature": signature}
        )

    def slack(
        self,
        body: bytes,
        content_type: str = "application/json",
        age_s: int = 0,
        key: str = KEYS["slack"],
    ) -> httpx2.Response:
        stamp = str(int(utcnow().timestamp()) - age_s)
        signature = "v0=" + digest(key, f"v0:{stamp}:".encode() + body).hex()
        return self.client.post(
            "/api/v1/intake/chat",
            content=body,
            headers={
                "x-slack-request-timestamp": stamp,
                "x-slack-signature": signature,
                "content-type": content_type,
            },
        )

    def slack_event(self, event: dict[str, Any] | None = None, **changes: Any) -> httpx2.Response:
        sent = {
            "type": "app_mention",
            "channel": "C0001",
            "ts": f"{int(utcnow().timestamp())}.000100",
            "text": "<@U0001> the load_sales task failed &amp; the report is empty",
            **(event or {}),
        }
        body = {
            "type": "event_callback",
            "team_id": "T0001",
            "api_app_id": "A0001",
            "event_id": "Ev1",
            "event": sent,
            **changes,
        }
        return self.slack(json.dumps(body).encode())

    def slack_command(self, **changes: str) -> httpx2.Response:
        fields = {
            "team_id": "T0001",
            "api_app_id": "A0001",
            "channel_id": "C0001",
            "command": "/tracer",
            "text": "the load_sales task failed",
            "trigger_id": "11.22.command",
            "response_url": "https://hooks.slack.com/commands/unused",
            **changes,
        }
        return self.slack(urlencode(fields).encode(), "application/x-www-form-urlencoded")

    def teams(self, key: str = KEYS["teams"], age_s: int = 0, **changes: Any) -> httpx2.Response:
        body = {
            "type": "message",
            "id": "1700000000001",
            "timestamp": iso(utcnow() - timedelta(seconds=age_s)),
            "text": "<at>Tracer</at> the <b>load_sales</b> task failed",
            "channelData": {"teamsChannelId": ROOM, "tenant": {"id": TENANT}},
            **changes,
        }
        raw = json.dumps(body).encode()
        signature = base64.b64encode(hmac.new(base64.b64decode(key), raw, hashlib.sha256).digest()).decode()
        return self.client.post(
            "/api/v1/intake/rooms", content=raw, headers={"authorization": f"HMAC {signature}"}
        )


@pytest.fixture
def sender(tmp_path: Path, api_db: Engine, migrator_engine: Engine) -> Iterator[Sender]:
    with migrator_engine.begin() as connection:
        connection.execute(text("update runs set status = 'completed' where status in ('queued', 'running')"))
        connection.execute(text("truncate signals, incident_signals, findings cascade"))
    settings = make_settings(
        tmp_path / "bundles",
        intake={"registry": registry(tmp_path)},
        auth={"public_url": "https://tracer.example.org/"},
    )
    with TestClient(create_app(settings, api_db)) as client:
        yield Sender(client)


def count(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text("select count(*) from signals")) or 0)


def stored(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "select s.source, s.source_event_id, s.project_scope, s.environment, s.resource_ref,"
                " s.payload_sanitised, r.status, p.scope from signals s join incident_signals x using (signal_id)"
                " join runs r on r.incident_id = x.incident_id join run_scopes p using (run_id)"
            )
        ).mappings()
        [found] = [dict(r) for r in row]
        return found


def test_a_pagerduty_incident_starts_one_investigation(
    sender: Sender, migrator_engine: Engine, api_db: Engine
) -> None:
    first = sender.pagerduty()
    assert first.status_code == 200, first.text
    again = sender.pagerduty(event_type="incident.triggered", id="evt-2")
    assert again.json() == {**first.json(), "duplicate": True} and count(migrator_engine) == 1
    held = stored(migrator_engine)
    assert held["source_event_id"] == "pagerduty:Q0001" and held["status"] == "queued"
    assert (held["project_scope"], held["environment"]) == ("orders", "production")
    assert held["resource_ref"] == {"display_name": "load_sales", "resource_type": "task"}
    assert held["payload_sanitised"]["link"] == "https://example.pagerduty.com/incidents/Q0001"
    assert "priya.raman@example.com" not in json.dumps(held, default=str)
    assert held["scope"]["live"] is True and "link" not in held["scope"]["alert"]
    ensure_reviewer(api_db, "rita", "correct horse")
    login(sender.client)
    [signal] = sender.client.get(f"/api/v1/incidents/{first.json()['incident_id']}").json()["signals"]
    assert signal["source"] == "pagerduty" and signal["link"].endswith("/incidents/Q0001")


def test_a_foreign_link_is_not_kept(sender: Sender, migrator_engine: Engine) -> None:
    sender.pagerduty(incident={"html_url": "https://pagerduty.com.evil.example/incidents/Q0001"})
    assert "link" not in stored(migrator_engine)["payload_sanitised"]


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"key": "wrong"}, 401),
        ({"channel": "unknown"}, 401),
        ({"channel": "pager-other"}, 401),
        ({"age_h": 60}, 403),
        ({"incident": {"service": {"id": "POTHER"}}}, 403),
        ({"incident": {"id": ""}}, 422),
        ({"occurred_at": "yesterday"}, 422),
        ({"event_type": "incident.resolved"}, 200),
        ({"event_type": "pagey.ping"}, 200),
    ],
)
def test_other_pagerduty_messages_start_nothing(
    sender: Sender, migrator_engine: Engine, changes: dict[str, Any], status: int
) -> None:
    answer = sender.pagerduty(**changes)
    assert answer.status_code == status and count(migrator_engine) == 0
    if status == 401:
        assert answer.json() == {"detail": "unknown channel or bad signature"}


def test_a_slack_mention_starts_one_investigation(sender: Sender, migrator_engine: Engine) -> None:
    stamp = f"{int(utcnow().timestamp())}.000200"
    first = sender.slack_event({"ts": stamp})
    assert first.status_code == 200, first.text
    assert sender.slack_event({"ts": stamp}, event_id="Ev2").json()["duplicate"] is True
    held = stored(migrator_engine)
    assert held["payload_sanitised"]["message"] == "the load_sales task failed & the report is empty"
    assert held["payload_sanitised"]["link"] == (
        f"https://example.slack.com/archives/C0001/p{stamp.replace('.', '')}"
    )
    assert held["source"] == "slack"


def test_slack_verifies_the_address_only_when_signed(sender: Sender) -> None:
    body = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
    assert sender.slack(body).json() == {"challenge": "abc"}
    assert sender.slack(body, key="wrong").status_code == 401
    assert sender.slack(body, age_s=400).status_code == 401


@pytest.mark.parametrize(
    ("event", "changes", "status"),
    [
        ({"channel": "C0009"}, {}, 403),
        ({}, {"team_id": "T0009"}, 403),
        ({}, {"api_app_id": "A0009"}, 403),
        ({"type": "message"}, {}, 200),
        ({"type": "reaction_added"}, {}, 200),
        ({"subtype": "message_changed"}, {}, 200),
        ({"thread_ts": "1.0"}, {}, 200),
        ({"app_id": "A0001"}, {}, 200),
        ({"text": "<@U0001>"}, {}, 200),
        ({"ts": "never"}, {}, 422),
    ],
)
def test_other_slack_messages_start_nothing(
    sender: Sender, migrator_engine: Engine, event: dict[str, Any], changes: dict[str, Any], status: int
) -> None:
    assert sender.slack_event(event, **changes).status_code == status
    assert count(migrator_engine) == 0


def test_a_slack_command_answers_the_caller_with_a_link_only(sender: Sender, migrator_engine: Engine) -> None:
    answer = sender.slack_command().json()
    held = stored(migrator_engine)
    assert (
        answer["response_type"] == "ephemeral" and "https://tracer.example.org/#/incidents/" in answer["text"]
    )
    assert "load_sales" not in answer["text"] and held["source_event_id"] == "slack:command:11.22.command"
    assert sender.slack_command().json()["text"].startswith("Already under investigation")
    assert "Describe the problem" in sender.slack_command(text="", trigger_id="3").json()["text"]
    assert count(migrator_engine) == 1


def test_a_button_in_chat_cannot_decide(sender: Sender, migrator_engine: Engine) -> None:
    action = {"type": "block_actions", "actions": [{"action_id": "approve"}]}
    refused = sender.slack(
        urlencode({"payload": json.dumps(action)}).encode(), "application/x-www-form-urlencoded"
    )
    card = sender.teams(value={"decision": "approve"})
    assert refused.status_code == card.status_code == 403
    assert "decisions are made in Tracer" in refused.json()["detail"]
    assert "decisions are made in Tracer" in card.json()["detail"]
    assert count(migrator_engine) == 0


def test_a_teams_message_starts_one_investigation(sender: Sender, migrator_engine: Engine) -> None:
    answer = sender.teams()
    assert answer.status_code == 200, answer.text
    assert answer.json()["type"] == "message" and "/#/incidents/" in answer.json()["text"]
    assert sender.teams().json()["text"].startswith("Already under investigation")
    held = stored(migrator_engine)
    assert held["payload_sanitised"]["message"] == "the load_sales task failed"
    assert held["payload_sanitised"]["link"].startswith("https://teams.microsoft.com/l/message/19%3Aroom")


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"key": base64.b64encode(b"wrong").decode()}, 401),
        ({"age_s": 600}, 403),
        ({"channelData": {"teamsChannelId": "19:other", "tenant": {"id": TENANT}}}, 403),
        ({"channelData": {"teamsChannelId": ROOM, "tenant": {"id": "other"}}}, 403),
        ({"text": "<at>Tracer</at>"}, 200),
        ({"id": ""}, 422),
    ],
)
def test_other_teams_messages_start_nothing(
    sender: Sender, migrator_engine: Engine, changes: dict[str, Any], status: int
) -> None:
    assert sender.teams(**changes).status_code == status and count(migrator_engine) == 0


@pytest.mark.parametrize("body", [b"", b"[]", b"not json", b'{"event": 5}', b'{"event": {"data": []}}'])
def test_a_signed_message_with_a_broken_layout_is_refused(sender: Sender, body: bytes) -> None:
    signature = f"v1={digest(KEYS['pagerduty'], body).hex()}"
    answer = sender.client.post(
        "/api/v1/intake/pager", content=body, headers={"x-pagerduty-signature": signature}
    )
    assert answer.status_code == 422


def test_an_oversized_message_is_refused_before_it_is_checked(sender: Sender) -> None:
    assert sender.client.post("/api/v1/intake/pager", content=b"x" * 300_000).status_code == 413


def test_chat_text_is_masked_and_cannot_choose_its_project(sender: Sender, migrator_engine: Engine) -> None:
    sender.slack_event(
        {"text": "<@U1> load_sales failed password=Tr0ub4dor&amp;3xyz", "project": "payroll"},
        project="payroll",
    )
    held = stored(migrator_engine)
    assert held["project_scope"] == "orders" and "Tr0ub4dor" not in json.dumps(held, default=str)


def test_both_secrets_are_accepted_during_a_rotation(
    tmp_path: Path, api_db: Engine, migrator_engine: Engine
) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    old.write_text("old-key")
    new.write_text("new-key")
    path = registry(tmp_path, CHANNELS[:1], secret_files=[str(new), str(old)])
    settings = make_settings(tmp_path / "bundles", intake={"registry": path})
    with TestClient(create_app(settings, api_db)) as client:
        sender = Sender(client)
        for key, status in (("old-key", 200), ("new-key", 200), (KEYS["pagerduty"], 401)):
            assert sender.pagerduty(key).status_code == status


def test_a_channel_writes_only_to_its_own_project_when_access_is_enforced(tmp_path: Path) -> None:
    held = hashlib.sha256(KEYS["pagerduty"].encode()).hexdigest()
    mapping = AccessMap.model_validate(
        {
            "organizations": [
                {
                    "key": "acme",
                    "name": "Acme",
                    "projects": [
                        {
                            "key": "orders",
                            "name": "Orders",
                            "members": {"rita": "owner"},
                            "intakes": {"pager": held},
                        },
                        {"key": "payroll", "name": "Payroll", "members": {"rita": "owner"}},
                    ],
                }
            ]
        }
    )
    with own_database("tracer_channel_test") as engines:
        api = create_engine(role_url("app_api", str(engines.migrator.url.database)))
        ensure_reviewer(api, "rita", "correct horse")
        configure(engines.migrator, mapping, apply=True)
        settings = make_settings(tmp_path / "bundles", intake={"registry": registry(tmp_path)})
        with TestClient(create_app(settings, api)) as client:
            sender = Sender(client)
            assert sender.pagerduty().status_code == 200
            other = sender.pagerduty(
                KEYS["pagerduty"] + "-other", "pager-other", incident={"service": {"id": "PPAY"}}
            )
            assert other.status_code == 404
        assert count(engines.migrator) == 1
        api.dispose()


@pytest.mark.parametrize(
    "changes",
    [
        {"provider": "email"},
        {"services": {}},
        {"project": "../x"},
        {"secret_files": []},
        {"notify": True},
        {"secret_files": ["/missing/key"]},
    ],
)
def test_an_unclear_channel_stops_the_service(tmp_path: Path, changes: dict[str, Any]) -> None:
    with pytest.raises(ChannelError):
        load_channels(registry(tmp_path, [CHANNELS[0]], **changes))


def test_the_example_registry_is_valid_and_off_by_default(tmp_path: Path) -> None:
    body = (ROOT / "config/intake.example.toml").read_text()
    for name in ("pagerduty_webhook", "slack_signing_secret", "teams_security_token"):
        (tmp_path / name).write_text("c2VjcmV0")
    path = tmp_path / "intake.toml"
    path.write_text(body.replace("/run/secrets", str(tmp_path)))
    assert [c.provider for c in load_channels(path).channels] == ["pagerduty", "slack", "teams"]
    assert load_channels(None).channels == ()
    missing = production(tmp_path, intake={"registry": tmp_path / "missing"})
    assert any("intake.registry" in p for p in problems(missing, "api"))

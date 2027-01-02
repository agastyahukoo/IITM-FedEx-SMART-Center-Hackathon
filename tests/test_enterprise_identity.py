import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from eval.inprocess import Engines, own_database, role_url
from tests.helpers import make_settings
from tests.identity_kit import CLIENT, ISSUER, FakeProvider
from tests.test_api_core import login
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer, open_session
from tracer.api.routes_scim import PATCH
from tracer.db.accounts import create_federated
from tracer.db.engine import make_engine
from tracer.db.tenant_access import AccessMap, configure

SCIM = {"Authorization": "Bearer provisioning-token"}


def access(**accounts: Any) -> AccessMap:
    members = {"owner": "owner"} | dict.fromkeys(accounts, "reviewer")
    return AccessMap.model_validate(
        {
            "accounts": accounts,
            "organizations": [
                {
                    "key": "north",
                    "name": "North",
                    "projects": [
                        {"key": "north-orders", "name": "Orders", "members": members},
                        {"key": "north-stock", "name": "Stock", "members": {"owner": "owner"}},
                    ],
                }
            ],
        }
    )


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[Engines, Engine]]:
    with own_database("tracer_identity_test") as engines:
        name = engines.migrator.url.database
        assert name
        api = make_engine(role_url("app_api", name))
        ensure_reviewer(api, "owner", "correct horse")
        ensure_reviewer(api, "root", "correct horse", "admin")
        with engines.migrator.begin() as connection:
            connection.execute(
                text(
                    "insert into incidents (incident_id, environment, project_scope) values"
                    " ('INC-orders','production','north-orders'), ('INC-stock','production','north-stock')"
                )
            )
        yield engines, api
        api.dispose()


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def client(database: tuple[Engines, Engine], provider: FakeProvider, tmp_path: Path) -> Iterator[TestClient]:
    engines, api = database
    with engines.migrator.begin() as connection:
        connection.execute(text("alter table account_events disable trigger account_events_immutable"))
        for statement in (
            "delete from account_events",
            "delete from sessions",
            "delete from sign_ins",
            "delete from login_failures",
            "delete from project_memberships",
            "delete from identities",
            "delete from reviewers where password_hash = '!'",
            "update workspace_access set enforced = false",
        ):
            connection.execute(text(statement))
        connection.execute(text("alter table account_events enable trigger account_events_immutable"))
    yield make_client(api, provider, tmp_path)


def make_client(api: Engine, provider: FakeProvider, tmp_path: Path, **oidc: Any) -> TestClient:
    settings = make_settings(
        tmp_path,
        oidc={"issuer": ISSUER, "client_id": CLIENT, "client_secret": "s3cret"} | oidc,
        auth={"public_url": "http://testserver"},
        scim_token="provisioning-token",
    )
    app = create_app(settings, api, identity_transport=httpx2.MockTransport(provider))
    return TestClient(app, follow_redirects=False)


def attempt(client: TestClient, provider: FakeProvider, **changes: str) -> httpx2.Response:
    started = client.get("/api/v1/auth/sso/start")
    assert started.status_code == 303 and started.headers["location"].startswith(f"{ISSUER}/authorize?")
    answer = provider.authorise(started.headers["location"]) | changes
    return client.get("/api/v1/auth/sso/callback", params=answer)


def person(subject: str = "person-1") -> dict[str, str]:
    return {"issuer": ISSUER, "subject": subject}


def test_known_subject_signs_in_and_sees_only_its_projects(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine]
) -> None:
    engines, _ = database
    assert configure(engines.migrator, access(priya=person()), apply=False)["accounts"] == 2
    with engines.migrator.connect() as connection:
        assert not connection.scalar(text("select count(*) from identities"))
    configure(engines.migrator, access(priya=person()), apply=True)
    provider.claims = {"email": "owner@example.test", "preferred_username": "owner"}
    done = attempt(client, provider)
    assert done.headers["location"] == "/"
    cookie = next(c for c in done.headers.get_list("set-cookie") if c.startswith("tracer_session="))
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    me = client.get("/api/v1/auth/me").json()
    assert (me["username"], me["role"], me["federated"]) == ("priya", "reviewer", True)
    assert [r["incident_id"] for r in client.get("/api/v1/incidents").json()] == ["INC-orders"]
    assert client.get("/api/v1/incidents/INC-stock").status_code == 404
    with engines.migrator.connect() as connection:
        assert connection.scalars(text("select action from account_events order by id")).all() == [
            "created",
            "signed_in",
        ]


def test_matching_email_or_username_never_links_an_unknown_subject(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine], tmp_path: Path
) -> None:
    engines, api = database
    configure(engines.migrator, access(priya=person()), apply=True)
    provider.claims = {"sub": "stranger", "email": "priya@example.test", "preferred_username": "priya"}
    assert attempt(client, provider).headers["location"] == "/#/sign-in/unknown"
    open_client = make_client(api, provider, tmp_path, provisioned_only=False)
    assert attempt(open_client, provider).headers["location"] == "/"
    me = open_client.get("/api/v1/auth/me").json()
    assert me["username"].startswith("sso-") and open_client.get("/api/v1/incidents").json() == []


def test_unknown_subject_is_refused_while_projects_are_not_enforced(
    provider: FakeProvider, client: TestClient, database: tuple[Engines, Engine], tmp_path: Path
) -> None:
    open_client = make_client(database[1], provider, tmp_path, provisioned_only=False)
    assert attempt(open_client, provider).headers["location"] == "/#/sign-in/unknown"


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://other.example.test"},
        {"aud": "another-client"},
        {"aud": [CLIENT, "another-client"]},
        {"azp": "another-client"},
        {"nonce": "replayed"},
        {"nonce": None},
        {"exp": int(time.time()) - 3600},
        {"exp": None},
        {"iat": int(time.time()) + 3600},
        {"sub": None},
        {"sub": ""},
    ],
)
def test_identity_token_claims_are_verified(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine], claims: dict[str, Any]
) -> None:
    configure(database[0].migrator, access(priya=person()), apply=True)
    provider.claims = claims
    assert attempt(client, provider).headers["location"] == "/#/sign-in/refused"
    assert client.get("/api/v1/auth/me").status_code == 401


def test_forged_signature_is_refused_and_rotated_keys_are_fetched(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine]
) -> None:
    configure(database[0].migrator, access(priya=person()), apply=True)
    assert attempt(client, provider).headers["location"] == "/"
    stranger = FakeProvider()
    provider.published, provider.key = [provider.key], stranger.key
    assert attempt(client, provider).headers["location"] == "/#/sign-in/refused"
    oidc = client.app.state.oidc  # type: ignore[attr-defined]
    provider.published = [stranger.key]
    oidc.keys_at -= 120
    assert attempt(client, provider).headers["location"] == "/"


def test_state_is_single_use_and_bound_to_the_browser(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine], tmp_path: Path
) -> None:
    configure(database[0].migrator, access(priya=person()), apply=True)
    assert attempt(client, provider, state="forged").headers["location"] == "/#/sign-in/expired"
    started = client.get("/api/v1/auth/sso/start")
    answer = provider.authorise(started.headers["location"])
    victim = make_client(database[1], provider, tmp_path)
    crossed = victim.get("/api/v1/auth/sso/callback", params=answer)
    assert crossed.headers["location"] == "/#/sign-in/expired"
    assert client.get("/api/v1/auth/sso/callback", params=answer).headers["location"] == "/"
    provider.authorise(started.headers["location"])
    again = client.get("/api/v1/auth/sso/callback", params=answer)
    assert again.headers["location"] == "/#/sign-in/expired"


def test_refused_consent_wrong_issuer_and_outage_return_to_sign_in(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine], tmp_path: Path
) -> None:
    configure(database[0].migrator, access(priya=person()), apply=True)
    assert attempt(client, provider, code="").headers["location"] == "/#/sign-in/refused"
    assert attempt(client, provider, iss="https://evil.test").headers["location"] == "/#/sign-in/refused"
    provider.down = True
    fresh = make_client(database[1], provider, tmp_path)
    assert fresh.get("/api/v1/auth/sso/start").headers["location"] == "/#/sign-in/unavailable"
    provider.down, provider.metadata = False, {"token_endpoint": "http://login.example.test/token"}
    assert fresh.get("/api/v1/auth/sso/start").headers["location"] == "/#/sign-in/unavailable"


def test_deactivation_ends_the_open_session_and_the_database_scope(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine], tmp_path: Path
) -> None:
    engines, api = database
    made = client.post("/scim/v2/Users", headers=SCIM, json={"userName": "Priya", "externalId": "person-1"})
    assert made.status_code == 201 and made.json()["userName"] == "priya"
    configure(engines.migrator, access(priya=person()), apply=True)
    assert attempt(client, provider).headers["location"] == "/"
    token = client.cookies["tracer_session"]
    assert client.get("/api/v1/incidents").json()
    user = f"/scim/v2/Users/{made.json()['id']}"
    off = {"schemas": [PATCH], "Operations": [{"op": "Replace", "path": "active", "value": "False"}]}
    assert client.patch(user, headers=SCIM, json=off).json()["active"] is False
    assert client.get("/api/v1/incidents").status_code == 401
    assert attempt(client, provider).headers["location"] == "/#/sign-in/disabled"
    with engines.migrator.begin() as connection:
        reviewer = connection.scalar(text("select reviewer_id from identities"))
        connection.execute(
            text(
                "insert into sessions (token_hash, reviewer_id, csrf_secret, expires_at)"
                " values (encode(sha256(convert_to(:t, 'UTF8')), 'hex'), :r, 'c', now() + interval '1 hour')"
            ),
            {"t": token, "r": reviewer},
        )
    from tracer.db.access import as_session

    with as_session(api, token).connect() as connection:
        assert connection.scalar(text("select count(*) from incidents")) == 0
    on = {"schemas": [PATCH], "Operations": [{"op": "replace", "value": {"active": True}}]}
    assert client.patch(user, headers=SCIM, json=on).json()["active"] is True
    assert attempt(client, provider).headers["location"] == "/"
    assert client.delete(user, headers=SCIM).status_code == 204
    assert client.get(user, headers=SCIM).json()["active"] is False
    with engines.migrator.connect() as connection:
        actions = connection.scalars(
            text("select action from account_events where actor = 'scim' order by id")
        ).all()
    assert actions == ["created", "disabled", "enabled", "disabled"]


def test_scim_contract(client: TestClient, database: tuple[Engines, Engine]) -> None:
    assert client.get("/scim/v2/Users").status_code == 401
    assert client.get("/scim/v2/Users", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/scim/v2/ServiceProviderConfig", headers=SCIM).json()["patch"]["supported"] is True
    bodies = [{"userName": f"user-{n}", "externalId": f"id-{n}"} for n in range(3)]
    made = [client.post("/scim/v2/Users", headers=SCIM, json=b).json() for b in bodies]
    clash = client.post("/scim/v2/Users", headers=SCIM, json={"userName": "user-9", "externalId": "id-1"})
    assert clash.status_code == 409 and clash.json()["scimType"] == "uniqueness"
    local = client.post("/scim/v2/Users", headers=SCIM, json={"userName": "owner", "externalId": "id-7"})
    assert local.status_code == 409
    page = client.get("/scim/v2/Users?startIndex=2&count=1", headers=SCIM).json()
    assert page["totalResults"] == 3 and [u["userName"] for u in page["Resources"]] == ["user-1"]
    for query, expected in (
        ('userName eq "user-2"', 1),
        ('externalId eq "id-0"', 1),
        ('userName eq "owner"', 0),
        ('userName eq "root"', 0),
    ):
        found = client.get("/scim/v2/Users", headers=SCIM, params={"filter": query}).json()
        assert found["totalResults"] == expected, query
    assert client.get("/scim/v2/Users", headers=SCIM, params={"filter": "active pr"}).status_code == 400
    user = f"/scim/v2/Users/{made[0]['id']}"
    moved = client.put(user, headers=SCIM, json={"userName": "user-0", "externalId": "someone-else"})
    assert moved.status_code == 400 and moved.json()["scimType"] == "mutability"
    renamed = client.put(user, headers=SCIM, json={"userName": "renamed", "externalId": "id-0"})
    assert renamed.json()["userName"] == "renamed"
    with database[1].connect() as connection:
        owner = connection.scalar(text("select reviewer_id from reviewers where username = 'owner'"))
    assert client.get(f"/scim/v2/Users/{owner}", headers=SCIM).status_code == 404
    assert client.delete(f"/scim/v2/Users/{owner}", headers=SCIM).status_code == 404
    assert client.get("/scim/v2/Groups", headers=SCIM).status_code == 404


def test_administrator_can_end_access_and_password_sign_in_can_be_limited(
    client: TestClient, database: tuple[Engines, Engine], tmp_path: Path, provider: FakeProvider
) -> None:
    _, api = database
    with api.begin() as connection:
        account = create_federated(connection, ISSUER, "person-9", "nina", "test")
    from tracer.api.deps import Principal

    token, _ = open_session(api, Principal(account.reviewer_id, "nina", "reviewer", ""), 8, False)
    client.cookies.set("tracer_session", token)
    assert client.get("/api/v1/auth/me").status_code == 200
    client.cookies.clear()
    csrf = login(client, "root")
    assert client.post("/api/v1/admin/accounts/nina/disable", headers=csrf).status_code == 200
    assert client.post("/api/v1/admin/accounts/root/disable", headers=csrf).status_code == 409
    listed = {a["username"]: a for a in client.get("/api/v1/admin/accounts").json()}
    assert listed["nina"] == {"username": "nina", "role": "reviewer", "active": False, "federated": True}
    reset = client.post(
        "/api/v1/admin/accounts/nina/password", headers=csrf, json={"new_password": "a long new one"}
    )
    assert reset.status_code == 409
    client.cookies.clear()
    client.cookies.set("tracer_session", token)
    assert client.get("/api/v1/auth/me").status_code == 401
    for mode, owner, root in (("admin", 403, 200), ("off", 403, 403)):
        settings = make_settings(tmp_path, auth={"local_login": mode})
        limited = TestClient(create_app(settings, api))
        for user, expected in (("owner", owner), ("root", root)):
            sent = {"username": user, "password": "correct horse"}
            assert limited.post("/api/v1/auth/login", json=sent).status_code == expected
    blank = client.post("/api/v1/auth/login", json={"username": "nina", "password": "!"})
    assert blank.status_code == 401


@pytest.mark.parametrize(
    ("incident", "location"),
    [("INC-01ABC", "/#/incidents/INC-01ABC"), ("//evil.example", "/"), ("a/../b", "/"), ("", "/")],
)
def test_a_shared_link_is_opened_after_sign_in(
    client: TestClient, provider: FakeProvider, database: tuple[Engines, Engine], incident: str, location: str
) -> None:
    configure(database[0].migrator, access(priya=person()), apply=True)
    started = client.get("/api/v1/auth/sso/start", params={"incident": incident})
    answer = provider.authorise(started.headers["location"])
    finished = client.get("/api/v1/auth/sso/callback", params=answer)
    assert finished.headers["location"] == location
    assert "tracer_return" not in client.cookies

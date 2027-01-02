from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import ROOT, make_settings
from tracer.api.app import create_app
from tracer.api.deps import DEFAULT_PASSWORD, UnsafeDefaults, ensure_reviewer
from tracer.common.settings import AuthConfig, Settings

LOCAL = ("127.0.0.1", 50000)


def app_for(tmp_path: Path, api_db: Engine, **auth: object) -> TestClient:
    strong = {k: "s" * 40 for k in ("session_secret", "webhook_secret", "gateway_token", "internal_token")}
    settings = make_settings(tmp_path, **strong)
    settings = settings.model_copy(update={"auth": AuthConfig(**auth)})
    return TestClient(create_app(settings, api_db), client=LOCAL)


@pytest.fixture
def accounts(api_db: Engine, migrator_engine: Engine) -> Iterator[None]:
    ensure_reviewer(api_db, "vera", "vera reviews things", "reviewer")
    ensure_reviewer(api_db, "otto", "otto reviews too", "reviewer")
    ensure_reviewer(api_db, "adele", "adele administers", "admin")
    yield
    with migrator_engine.begin() as connection:
        connection.execute(text("delete from login_failures"))
        for name in ("vera", "otto", "adele", "boot-admin", "boot-demo", "boot-demo2"):
            connection.execute(
                text(
                    "delete from sessions where reviewer_id in (select reviewer_id from reviewers where username = :u)"
                ),
                {"u": name},
            )
            connection.execute(text("delete from reviewers where username = :u"), {"u": name})


def sign_in(client: TestClient, user: str, password: str) -> dict[str, object]:
    response = client.post("/api/v1/auth/login", json={"username": user, "password": password})
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


def csrf(body: dict[str, object]) -> dict[str, str]:
    return {"X-CSRF-Token": str(body["csrf_token"])}


def test_default_password_refused_on_a_non_loopback_bind(
    tmp_path: Path, api_db: Engine, accounts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRACER_ADMIN", f"boot-admin:{DEFAULT_PASSWORD}")
    with pytest.raises(UnsafeDefaults, match="boot-admin"):
        app_for(tmp_path, api_db, bind="0.0.0.0")
    with pytest.raises(UnsafeDefaults):
        app_for(tmp_path, api_db, bind="192.168.1.20")
    client = app_for(tmp_path, api_db, bind="127.0.0.1")
    body = sign_in(client, "boot-admin", DEFAULT_PASSWORD)
    assert body["default_password"] is True and body["default_accounts"] == ["boot-admin"]


def test_other_passwords_start_on_any_bind(
    tmp_path: Path, api_db: Engine, accounts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRACER_ADMIN", "boot-admin:a strong unique phrase")
    client = app_for(tmp_path, api_db, bind="0.0.0.0")
    body = sign_in(client, "boot-admin", "a strong unique phrase")
    assert body["default_password"] is False and body["default_accounts"] == []


def test_demo_hint_only_in_demo_mode_on_loopback(
    tmp_path: Path, api_db: Engine, accounts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRACER_DEMO_REVIEWER", f"boot-demo:{DEFAULT_PASSWORD}")

    def hint(client: TestClient) -> str | None:
        value = client.get("/api/v1/auth/login").json()["demo_hint"]
        return str(value) if value is not None else None

    assert hint(app_for(tmp_path, api_db)) is None
    assert hint(app_for(tmp_path, api_db, demo_mode=True)) == f"Demo reviewer: boot-demo / {DEFAULT_PASSWORD}"
    remote = TestClient(
        create_app(make_settings(tmp_path).model_copy(update={"auth": AuthConfig(demo_mode=True)}), api_db),
        client=("10.0.0.7", 4000),
    )
    assert hint(remote) is None
    monkeypatch.setenv("TRACER_DEMO_REVIEWER", "boot-demo2:another long password")
    assert hint(app_for(tmp_path, api_db, demo_mode=True, bind="0.0.0.0")) is None
    assert (
        hint(app_for(tmp_path, api_db, demo_mode=True))
        == "Demo reviewer: boot-demo2 / the password set in .env"
    )


def test_failed_sign_ins_are_rate_limited(tmp_path: Path, api_db: Engine, accounts: None) -> None:
    client = app_for(tmp_path, api_db, login_attempts=3, login_window_s=60)
    for _ in range(3):
        assert (
            client.post("/api/v1/auth/login", json={"username": "vera", "password": "wrong"}).status_code
            == 401
        )
    blocked = client.post("/api/v1/auth/login", json={"username": "vera", "password": "vera reviews things"})
    assert blocked.status_code == 429 and 0 < int(blocked.headers["retry-after"]) <= 60
    assert (
        client.post("/api/v1/auth/login", json={"username": "VERA", "password": "wrong"}).status_code == 429
    )
    sign_in(client, "otto", "otto reviews too")


def test_every_copy_of_the_service_keeps_the_same_limit(
    tmp_path: Path, api_db: Engine, accounts: None
) -> None:
    first, second = (app_for(tmp_path, api_db, login_attempts=2, login_window_s=60) for _ in range(2))
    wrong = {"username": "vera", "password": "wrong"}
    assert [c.post("/api/v1/auth/login", json=wrong).status_code for c in (first, second)] == [401, 401]
    assert [c.post("/api/v1/auth/login", json=wrong).status_code for c in (first, second)] == [429, 429]


def test_one_address_is_limited_across_usernames(tmp_path: Path, api_db: Engine, accounts: None) -> None:
    client = app_for(tmp_path, api_db, login_attempts=2, login_window_s=60)
    for index in range(8):
        client.post("/api/v1/auth/login", json={"username": f"nobody{index}", "password": "x"})
    assert (
        client.post(
            "/api/v1/auth/login", json={"username": "otto", "password": "otto reviews too"}
        ).status_code
        == 429
    )


def test_idle_session_expires(
    tmp_path: Path, api_db: Engine, migrator_engine: Engine, accounts: None
) -> None:
    client = app_for(tmp_path, api_db, idle_minutes=15)
    body = sign_in(client, "vera", "vera reviews things")
    assert client.get("/api/v1/auth/me").json()["idle_minutes"] == 15
    with migrator_engine.begin() as connection:
        connection.execute(
            text(
                "update sessions set last_seen_at = now() - interval '16 minutes'"
                " where reviewer_id = (select reviewer_id from reviewers where username = 'vera')"
            )
        )
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.post("/api/v1/auth/logout", headers=csrf(body)).status_code == 401
    with migrator_engine.connect() as connection:
        left = connection.execute(
            text(
                "select count(*) from sessions s join reviewers r using (reviewer_id) where r.username = 'vera'"
            )
        ).scalar_one()
    assert left == 0


def test_activity_keeps_a_session_alive(
    tmp_path: Path, api_db: Engine, migrator_engine: Engine, accounts: None
) -> None:
    client = app_for(tmp_path, api_db, idle_minutes=15)
    sign_in(client, "vera", "vera reviews things")
    with migrator_engine.begin() as connection:
        connection.execute(
            text(
                "update sessions set last_seen_at = now() - interval '14 minutes'"
                " where reviewer_id = (select reviewer_id from reviewers where username = 'vera')"
            )
        )
    assert client.get("/api/v1/auth/me").status_code == 200
    with migrator_engine.connect() as connection:
        seen = connection.execute(
            text(
                "select max(last_seen_at) > now() - interval '1 minute' from sessions s"
                " join reviewers r using (reviewer_id) where r.username = 'vera'"
            )
        ).scalar_one()
    assert seen is True


def test_change_password(tmp_path: Path, api_db: Engine, accounts: None) -> None:
    client = app_for(tmp_path, api_db)
    other = app_for(tmp_path, api_db)
    body = sign_in(client, "vera", "vera reviews things")
    sign_in(other, "vera", "vera reviews things")
    url = "/api/v1/auth/password"
    assert (
        client.post(url, json={"current_password": "vera reviews things", "new_password": "x"}).status_code
        == 403
    )
    wrong = {"current_password": "not it", "new_password": "a new long secret"}
    assert client.post(url, json=wrong, headers=csrf(body)).status_code == 403
    for weak, reason in (
        ("short", "at least"),
        (DEFAULT_PASSWORD, "default"),
        ("vera reviews things", "differ"),
        ("i am vera now ok", "username"),
    ):
        response = client.post(
            url, json={"current_password": "vera reviews things", "new_password": weak}, headers=csrf(body)
        )
        assert response.status_code == 422 and reason in response.json()["detail"]
    done = client.post(
        url,
        json={"current_password": "vera reviews things", "new_password": "a new long secret"},
        headers=csrf(body),
    )
    assert done.status_code == 200 and done.json()["default_password"] is False
    assert client.get("/api/v1/auth/me").status_code == 200
    assert other.get("/api/v1/auth/me").status_code == 401
    assert (
        client.post(
            "/api/v1/auth/login", json={"username": "vera", "password": "vera reviews things"}
        ).status_code
        == 401
    )
    sign_in(client, "vera", "a new long secret")


def test_admin_resets_a_default_account(
    tmp_path: Path, api_db: Engine, accounts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRACER_DEMO_REVIEWER", f"boot-demo:{DEFAULT_PASSWORD}")
    client = app_for(tmp_path, api_db)
    reviewer = app_for(tmp_path, api_db)
    demo = sign_in(reviewer, "boot-demo", DEFAULT_PASSWORD)
    assert demo["default_password"] is True and demo["default_accounts"] == []
    admin = sign_in(client, "adele", "adele administers")
    assert admin["default_accounts"] == ["boot-demo"]
    url = "/api/v1/admin/accounts/boot-demo/password"
    assert (
        reviewer.post(url, json={"new_password": "demo has a real one"}, headers=csrf(demo)).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/admin/accounts/adele/password",
            json={"new_password": "something else long"},
            headers=csrf(admin),
        ).status_code
        == 409
    )
    assert (
        client.post(url, json={"new_password": "demo has a real one"}, headers=csrf(admin)).status_code == 200
    )
    assert client.get("/api/v1/auth/me").json()["default_accounts"] == []
    assert reviewer.get("/api/v1/auth/me").status_code == 401
    sign_in(reviewer, "boot-demo", "demo has a real one")


def test_no_test_relies_on_default_credentials() -> None:
    sources = [*ROOT.glob("tests/**/*.py"), *ROOT.glob("ui/e2e/**/*.ts"), *ROOT.glob("ui/src/**/*.ts*")]
    assert sources
    assert [str(path.relative_to(ROOT)) for path in sources if DEFAULT_PASSWORD in path.read_text()] == []


@pytest.mark.parametrize("secret", ["session_secret", "webhook_secret", "gateway_token", "internal_token"])
def test_a_built_in_development_secret_is_refused_on_a_non_loopback_bind(
    tmp_path: Path, api_db: Engine, monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    strong = {k: "s" * 40 for k in ("session_secret", "webhook_secret", "gateway_token", "internal_token")}
    weak = make_settings(
        tmp_path, auth={"bind": "0.0.0.0"}, **(strong | {secret: Settings.model_fields[secret].default})
    )
    with pytest.raises(UnsafeDefaults, match=secret):
        create_app(weak, api_db)
    create_app(make_settings(tmp_path, auth={"bind": "0.0.0.0"}, **strong), api_db)
    create_app(make_settings(tmp_path, auth={"bind": "127.0.0.1"}), api_db)

import base64
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import app.account_actions as mail
from app import mfa
from app.account_actions import deliver_one
from app.application import create_app
from app.database import create_database_engine
from app.security import SECURE_SESSION_COOKIE, hash_password
from settings import Settings, load_settings

PASSWORD = "synthetic account password"
NEW_PASSWORD = "synthetic replacement password"
EMAIL = "new-reader@example.com"


@pytest.fixture
def production(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, Settings]]:
    settings = load_settings().model_copy(
        update={
            "app_env": "prod",
            "smtp_host": "mail.example.com",
            "public_origin": "https://testserver",
            "account_key": SecretStr("1a" * 32),
            "privacy_journal_file": tmp_path / "erased.log",
        }
    )
    monkeypatch.setattr(mail, "deliver_one", lambda *_: False)
    with TestClient(
        create_app(settings),
        base_url="https://testserver",
        headers={"X-LifeFlow-Request": "1"},
    ) as client:
        yield client, settings


def action_token(settings: Settings, database: str, email: str, purpose: str) -> str:
    with psycopg.connect(database) as db:
        row = db.execute(
            "SELECT nonce FROM account_actions JOIN users ON users.id = user_id WHERE email = %s AND purpose = %s",
            (email, purpose),
        ).fetchone()
    assert row is not None
    return mail.signed_token(settings, row[0], purpose)


def verified(client: TestClient, settings: Settings, database: str) -> None:
    assert client.post("/auth/register", json={"email": EMAIL}).status_code == 202
    token = action_token(settings, database, EMAIL, "signup")
    assert (
        client.post(
            "/auth/verify", json={"token": token, "password": PASSWORD}
        ).status_code
        == 200
    )


def test_queued_mail_is_delivered_once(
    production: tuple[TestClient, Settings],
    database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, settings = production
    received = []
    monkeypatch.setattr(
        mail, "send_message", lambda _settings, *message: received.append(message)
    )
    assert client.post("/auth/register", json={"email": EMAIL}).status_code == 202
    engine = create_database_engine(settings)
    try:
        assert deliver_one(engine, settings)
        assert not deliver_one(engine, settings)
    finally:
        engine.dispose()
    assert received == [
        (EMAIL, "signup", action_token(settings, database, EMAIL, "signup"))
    ]


def test_email_ownership_and_reset(
    production: tuple[TestClient, Settings], database: str
) -> None:
    client, settings = production
    registration = client.post("/auth/register", json={"email": EMAIL})
    assert registration.status_code == 202
    assert (
        client.post("/auth/register", json={"email": EMAIL}).json()
        == registration.json()
    )
    assert (
        client.post(
            "/auth/login", json={"email": EMAIL, "password": PASSWORD}
        ).status_code
        == 401
    )
    token = action_token(settings, database, EMAIL, "signup")
    new_account = client.post(
        "/auth/verify", json={"token": token, "password": PASSWORD}
    )
    assert new_account.status_code == 200
    cookie = new_account.headers["set-cookie"]
    assert cookie.startswith(f"{SECURE_SESSION_COOKIE}=")
    assert all(
        flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=lax", "Path=/")
    )
    assert (
        client.post(
            "/auth/verify", json={"token": token, "password": PASSWORD}
        ).status_code
        == 400
    )
    assert (
        client.post("/auth/register", json={"email": EMAIL}).json()
        == registration.json()
    )
    previous = client.cookies[SECURE_SESSION_COOKIE]
    known = client.post("/auth/forgot", json={"email": EMAIL})
    unknown = client.post("/auth/forgot", json={"email": "unknown-reader@example.com"})
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    token = action_token(settings, database, EMAIL, "reset")
    with psycopg.connect(database) as db:
        db.execute(
            "UPDATE account_actions SET expires_at = now() - interval '1 day' WHERE purpose = 'reset'"
        )
    assert (
        client.post(
            "/auth/reset", json={"token": token, "password": NEW_PASSWORD}
        ).status_code
        == 400
    )
    assert client.post("/auth/forgot", json={"email": EMAIL}).status_code == 202
    token = action_token(settings, database, EMAIL, "reset")
    assert (
        client.post(
            "/auth/reset", json={"token": token, "password": NEW_PASSWORD}
        ).status_code
        == 204
    )
    assert (
        client.get(
            "/tasks", headers={"Cookie": f"{SECURE_SESSION_COOKIE}={previous}"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/reset", json={"token": token, "password": NEW_PASSWORD}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/auth/login", json={"email": EMAIL, "password": NEW_PASSWORD}
        ).status_code
        == 200
    )


def test_existing_account_preserves_data_through_verification(
    production: tuple[TestClient, Settings], database: str
) -> None:
    client, settings = production
    with psycopg.connect(database) as db:
        row = db.execute(
            "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id",
            (EMAIL, hash_password(PASSWORD)),
        ).fetchone()
        assert row is not None
        db.execute(
            "INSERT INTO tasks (owner_id, title) VALUES (%s, 'Legacy task')", (row[0],)
        )
    assert (
        client.post(
            "/auth/login", json={"email": EMAIL, "password": PASSWORD}
        ).status_code
        == 202
    )
    assert client.get("/tasks").status_code == 401
    token = action_token(settings, database, EMAIL, "verify_existing")
    assert (
        client.post(
            "/auth/verify", json={"token": token, "password": NEW_PASSWORD}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/verify", json={"token": token, "password": PASSWORD}
        ).status_code
        == 200
    )
    assert client.get("/tasks").json()[0]["title"] == "Legacy task"


def test_password_only_registration_keeps_email_unverified(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("REQUIRE_EMAIL_CONFIRMATION", "false")
    settings = load_settings()
    credentials = {"email": EMAIL, "password": PASSWORD}

    with TestClient(
        create_app(settings),
        base_url="https://testserver",
        headers={"X-LifeFlow-Request": "1"},
    ) as client:
        assert client.get("/app/config").json()["email_confirmation"] is False
        registered = client.post("/auth/register", json=credentials)
        assert registered.status_code == 201
        assert registered.headers["set-cookie"].startswith(f"{SECURE_SESSION_COOKIE}=")
        assert client.get("/auth/me").json()["email"] == EMAIL
        assert client.post("/auth/logout").status_code == 204
        assert (
            client.post("/auth/login", json={**credentials, "password": NEW_PASSWORD})
        ).status_code == 401
        assert client.post("/auth/login", json=credentials).status_code == 200
        assert client.post("/tasks", json={"title": "My first task"}).status_code == 201

    with psycopg.connect(database) as db:
        assert db.execute(
            "SELECT email_verified_at FROM users WHERE email = %s", (EMAIL,)
        ).fetchone() == (None,)


def test_enabling_email_confirmation_keeps_mfa_required(
    production: tuple[TestClient, Settings], database: str
) -> None:
    client, settings = production
    password_only = settings.model_copy(update={"require_email_confirmation": False})
    credentials = {"email": EMAIL, "password": PASSWORD}
    with TestClient(
        create_app(password_only),
        base_url="https://testserver",
        headers={"X-LifeFlow-Request": "1"},
    ) as direct:
        assert direct.post("/auth/register", json=credentials).status_code == 201
        setup = direct.post("/auth/mfa/setup", json={"password": PASSWORD})
        assert setup.status_code == 200
        secret = base64.b32decode(setup.json()["secret"])
        step = int(mfa.time()) // 30
        enabled = direct.post(
            "/auth/mfa/enable",
            json={"password": PASSWORD, "code": mfa.totp(secret, step)},
        )
        assert enabled.status_code == 200

    assert client.post("/auth/forgot", json={"email": EMAIL}).status_code == 202
    with psycopg.connect(database) as db:
        assert db.execute(
            "SELECT count(*) FROM account_actions WHERE purpose = 'reset'"
        ).fetchone() == (0,)
    assert client.post("/auth/login", json=credentials).status_code == 202
    token = action_token(settings, database, EMAIL, "verify_existing")
    confirmation = client.post(
        "/auth/verify", json={"token": token, "password": PASSWORD}
    )
    assert confirmation.status_code == 200
    assert client.get("/auth/me").status_code == 401
    assert (
        client.post(
            "/auth/mfa/login",
            json={
                "token": confirmation.json()["challenge"],
                "code": enabled.json()["recovery_codes"][0],
            },
        ).status_code
        == 200
    )


def test_mfa_storage_login_and_change(
    production: tuple[TestClient, Settings],
    database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, settings = production
    verified(client, settings, database)
    setup = client.post("/auth/mfa/setup", json={"password": PASSWORD})
    assert setup.status_code == 200
    secret = base64.b32decode(setup.json()["secret"])
    with psycopg.connect(database) as db:
        row = db.execute("SELECT secret FROM mfa_credentials").fetchone()
        assert row is not None and len(row[0]) == 48 and secret not in row[0]
    step = 50_000_000
    monkeypatch.setattr(mfa, "time", lambda: step * 30)
    enrollment = client.post(
        "/auth/mfa/enable", json={"password": PASSWORD, "code": mfa.totp(secret, step)}
    )
    assert enrollment.status_code == 200
    codes = enrollment.json()["recovery_codes"]
    assert len(set(codes)) == 8
    assert client.post("/auth/logout").status_code == 204
    challenge = client.post(
        "/auth/login", json={"email": EMAIL, "password": PASSWORD}
    ).json()["challenge"]
    assert client.get("/tasks").status_code == 401
    assert (
        client.post(
            "/auth/mfa/login", json={"token": challenge, "code": mfa.totp(secret, step)}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/mfa/login", json={"token": challenge, "code": codes[0]}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/auth/mfa/login", json={"token": challenge, "code": codes[0]}
        ).status_code
        == 400
    )
    previous = client.cookies[SECURE_SESSION_COOKIE]
    assert (
        client.post(
            "/auth/password",
            json={"password": PASSWORD, "new_password": NEW_PASSWORD, "code": codes[0]},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/password",
            json={"password": PASSWORD, "new_password": NEW_PASSWORD, "code": codes[1]},
        ).status_code
        == 204
    )
    assert (
        client.get(
            "/tasks", headers={"Cookie": f"{SECURE_SESSION_COOKIE}={previous}"}
        ).status_code
        == 401
    )


def test_erasure_and_browser_session_boundary(
    production: tuple[TestClient, Settings], database: str
) -> None:
    client, settings = production
    verified(client, settings, database)
    guard = client.get("/auth/me").headers["X-LifeFlow-Session"]
    task = client.post("/tasks", json={"title": "Personal data"}).json()
    assert (
        client.post(
            "/goals", json={"title": "Goal", "task_ids": [task["id"]]}
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/finance/transactions",
            json={
                "kind": "expense",
                "amount": "20.00",
                "currency": "RUB",
                "category": "Examples",
                "occurred_on": "2026-11-28",
            },
        ).status_code
        == 201
    )
    assert client.post("/auth/logout").status_code == 204
    assert (
        client.post(
            "/auth/login", json={"email": EMAIL, "password": PASSWORD}
        ).status_code
        == 200
    )
    assert (
        client.get("/tasks", headers={"X-LifeFlow-Session": guard}).status_code == 401
    )
    assert (
        client.request(
            "DELETE", "/auth/account", json={"password": PASSWORD}
        ).status_code
        == 204
    )
    assert client.get("/tasks").status_code == 401
    with psycopg.connect(database) as db:
        for table in (
            "users",
            "tasks",
            "goals",
            "finance_transactions",
            "login_sessions",
        ):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        row = db.execute("SELECT account_uuid FROM deleted_accounts").fetchone()
        assert row is not None
    assert settings.privacy_journal_file is not None
    assert settings.privacy_journal_file.read_text().strip() == str(row[0])

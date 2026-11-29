from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.application import create_app
from app.availability import MAX_REQUEST_BYTES
from app.security import token_hash
from settings import Settings, load_settings


def test_request_size_limit_preserves_service() -> None:
    app = create_app(
        Settings.model_validate(
            {"APP_ENV": "dev", "DATABASE_URL": "postgresql://localhost/test"}
        )
    )
    with TestClient(app) as client:
        result = client.post("/auth/login", content=b" " * (MAX_REQUEST_BYTES + 1))
        assert result.status_code == 413
        assert client.get("/version").status_code == 200


def test_task_description_and_goal_membership_have_limits(client: TestClient) -> None:
    assert (
        client.post(
            "/tasks", json={"title": "Task", "description": "a" * 4001}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/goals", json={"title": "Goal", "task_ids": list(range(1, 102))}
        ).status_code
        == 400
    )


def test_rate_counters_are_shared_across_instances(database: str, monkeypatch) -> None:
    from sqlalchemy.orm import Session

    from app.database import create_database_engine
    from app.models import AuthAttempt

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2030, 1, 1, 0, 0, tzinfo=UTC)

    monkeypatch.setattr("app.security.datetime", FixedClock)
    settings = load_settings()
    engine = create_database_engine(settings)
    expiry = "2030-01-01T00:01:00+00:00"
    with Session(engine) as session:
        session.add(
            AuthAttempt(
                key=token_hash(f"login/account/reader@example.com/{expiry}"),
                count=8,
                expires_at=datetime.fromisoformat(expiry),
            )
        )
        session.commit()
    engine.dispose()

    with TestClient(
        create_app(settings), headers={"X-LifeFlow-Request": "1"}
    ) as fresh_app:
        result = fresh_app.post(
            "/auth/login",
            json={
                "email": "reader@example.com",
                "password": "synthetic account password",
            },
        )
        assert result.status_code == 429
        assert int(result.headers["Retry-After"]) > 0

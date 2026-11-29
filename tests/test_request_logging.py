import json
from uuid import UUID

from fastapi import Request
from fastapi.testclient import TestClient
from pytest import CaptureFixture

from app.application import create_app
from settings import Settings


def test_request_id_correlates_response_and_safe_route_log(
    capsys: CaptureFixture[str],
) -> None:
    app = create_app(
        Settings.model_validate(
            {"APP_ENV": "prod", "DATABASE_URL": "postgresql://localhost/db"}
        )
    )

    @app.get("/examples/{item_id}")
    def example(item_id: str, request: Request) -> dict[str, str]:
        request.state.user_id = 42
        return {"item": item_id}

    with TestClient(app) as client:
        response = client.get(
            "/examples/private-segment?token=private-query",
            headers={
                "X-Request-ID": "practice7-example",
                "Authorization": "private-header",
            },
        )

    assert response.headers["X-Request-ID"] == "practice7-example"
    output = capsys.readouterr().out
    assert "private-" not in output
    entry = json.loads(output)
    assert entry["request_id"] == "practice7-example"
    assert entry["path"] == "/examples/{item_id}"
    assert entry["method"] == "GET"
    assert entry["user_id"] == 42
    assert entry["level"] == "info"
    assert entry["timestamp"].endswith("Z")
    assert entry["status_code"] == 200


def test_request_logging_handles_invalid_id_and_errors(
    capsys: CaptureFixture[str],
) -> None:
    app = create_app(
        Settings.model_validate(
            {"APP_ENV": "prod", "DATABASE_URL": "postgresql://localhost/db"}
        )
    )

    @app.get("/failed-example")
    def failed_example() -> None:
        raise RuntimeError("private-details")

    with TestClient(app) as client:
        missing = client.get("/missing", headers={"X-Request-ID": "invalid id"})
        failed = client.get("/failed-example")

    assert missing.status_code == 404
    assert failed.status_code == 500
    assert UUID(missing.headers["X-Request-ID"]).version == 4
    assert UUID(failed.headers["X-Request-ID"]).version == 4
    output = capsys.readouterr().out
    assert "private-details" not in output
    warning, error = map(json.loads, output.splitlines())
    assert warning["level"] == "warning"
    assert warning["user_id"] is None
    assert error["level"] == "error"
    assert error["request_id"] == failed.headers["X-Request-ID"]
    assert error["exception"] == "RuntimeError"


def test_authenticated_request_logs_internal_user_id(
    client: TestClient, capsys: CaptureFixture[str]
) -> None:
    response = client.get("/auth/me", headers={"X-Request-ID": "practice7-account"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "practice7-account"

    output = capsys.readouterr().out
    assert "reader@example.com" not in output
    assert "lifeflow_session" not in output
    entry = next(
        json.loads(line) for line in output.splitlines() if "practice7-account" in line
    )
    assert entry["path"] == "/auth/me"
    assert isinstance(entry["user_id"], int)

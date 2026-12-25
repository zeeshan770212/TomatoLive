import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api import health
from app.errors import ConflictError, RateLimitedError
from app.main import create_app
from app.observability import JsonFormatter, request_id_var


class Body(BaseModel):
    quantity: int


@pytest.fixture
def app() -> FastAPI:
    app = create_app()

    @app.get("/boom/{kind}")
    def boom(kind: str) -> None:
        raise {
            "conflict": ConflictError("Expired", code="OFFER_EXPIRED", details={"offer_id": "o1"}),
            "limited": RateLimitedError("Slow down", headers={"Retry-After": "7"}),
            "redis": RedisConnectionError("redis://:hunter2@internal"),
            "bug": RuntimeError("hunter2"),
        }[kind]

    @app.post("/echo")
    def echo(body: Body) -> Body:
        return body

    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/boom/conflict", 409, "OFFER_EXPIRED"),
        ("GET", "/boom/redis", 503, "DEPENDENCY_UNAVAILABLE"),
        ("GET", "/boom/bug", 500, "INTERNAL_ERROR"),
        ("GET", "/missing", 404, "NOT_FOUND"),
        ("DELETE", "/health/live", 405, "METHOD_NOT_ALLOWED"),
        ("POST", "/echo", 422, "VALIDATION_ERROR"),
    ],
)
def test_every_failure_uses_the_same_envelope(
    client: TestClient, method: str, path: str, status: int, code: str
) -> None:
    response = client.request(method, path)
    assert response.status_code == status
    assert set(response.json()) == {"error"}
    error = response.json()["error"]
    assert error["code"] == code
    assert error["message"]
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert "hunter2" not in response.text


def test_details_and_headers_reach_the_client(client: TestClient) -> None:
    assert client.get("/boom/conflict").json()["error"]["details"] == {"offer_id": "o1"}
    assert client.get("/boom/limited").headers["Retry-After"] == "7"


def test_validation_names_the_field_but_not_the_value(client: TestClient) -> None:
    response = client.post("/echo", json={"quantity": "hunter2"})
    assert response.json()["error"]["details"]["fields"][0]["field"] == "quantity"
    assert "hunter2" not in response.text


def test_request_id_is_kept_when_safe_and_replaced_when_not(client: TestClient) -> None:
    for supplied, kept in (("abc-123", True), ("bad id\t{}", False), ("x" * 65, False)):
        returned = client.get("/health/live", headers={"X-Request-ID": supplied}).headers[
            "X-Request-ID"
        ]
        assert (returned == supplied) is kept


def test_metrics_label_routes_by_template(client: TestClient) -> None:
    client.get("/boom/conflict")
    client.get("/some/unknown/path")
    body = client.get("/metrics").text
    assert 'route="/boom/{kind}",status="409"' in body
    assert "/some/unknown/path" not in body


def test_docs_are_served(client: TestClient) -> None:
    assert client.get("/docs").status_code == 200
    assert "/health/ready" in client.get("/openapi.json").json()["paths"]


def test_not_ready_response_hides_the_cause(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down() -> None:
        raise RuntimeError("postgresql://user:hunter2@internal")

    monkeypatch.setattr(health, "check_database", down)
    monkeypatch.setattr(health, "check_redis", lambda: None)
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "unavailable", "redis": "ok"},
    }


def test_logs_are_json_with_correlation() -> None:
    record = logging.makeLogRecord({"msg": "order.created", "levelname": "INFO", "order_id": "o1"})
    token = request_id_var.set("req-1")
    try:
        entry = json.loads(JsonFormatter("api").format(record))
    finally:
        request_id_var.reset(token)
    assert entry["event"] == "order.created"
    assert (entry["service"], entry["request_id"], entry["order_id"]) == ("api", "req-1", "o1")

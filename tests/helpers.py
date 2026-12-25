"""Drives the API the way the evaluators' harness would."""

import hashlib
import hmac
import json
import time
import uuid
from typing import Any

from fastapi.testclient import TestClient
from httpx import Response

SECRET = "whsec_aiopen_r2_test"
NEAR = {"lat": 17.385, "lng": 78.4867}


def signature(body: bytes, timestamp: int | None = None, secret: str = SECRET) -> str:
    """Written from the brief, independently of the application's own code."""
    t = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


class Api:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def actors(self, riders: int = 1, restaurants: int = 1, customers: int = 1) -> dict[str, Any]:
        response = self.client.post(
            "/api/eval/actors",
            json={
                "riders": riders,
                "restaurants": restaurants,
                "customers": customers,
                "near": NEAR,
                "rider_capacity": 2,
            },
        )
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    def get(self, path: str, actor: dict[str, Any]) -> Response:
        return self.client.get(path, headers=bearer(actor))

    def order(
        self, customer: dict[str, Any], body: dict[str, Any], key: str | None = None
    ) -> Response:
        headers = bearer(customer) | {"Idempotency-Key": key or str(uuid.uuid4())}
        return self.client.post("/api/orders", json=body, headers=headers)

    def status(self, actor: dict[str, Any], order_id: str, status: str, **extra: Any) -> Response:
        return self.client.post(
            f"/api/orders/{order_id}/status",
            json={"status": status, **extra},
            headers=bearer(actor),
        )

    def pay(self, order: dict[str, Any], event_id: str | None = None, **data: Any) -> Response:
        event = {
            "id": event_id or f"evt_{uuid.uuid4()}",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": order["total"], **data},
        }
        return self.webhook(json.dumps(event).encode())

    def webhook(self, body: bytes, header: str | None = None) -> Response:
        return self.client.post(
            "/api/payments/webhook",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Signature": signature(body) if header is None else header,
            },
        )


def bearer(actor: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {actor['token']}"}


def code(response: Response) -> str:
    value: str = response.json()["error"]["code"]
    return value

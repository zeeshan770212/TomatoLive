"""Razorpay's API: orders, captures, refunds, and its two signatures.

Only test keys are accepted (app/config.py), so no real money can move.
"""

import hashlib
import hmac
import logging
from functools import lru_cache
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from app.config import get_settings

PROVIDER = "razorpay"
MINIMUM_MINOR = 100  # Razorpay refuses to charge less than ₹1

logger = logging.getLogger(__name__)


class RazorpayError(Exception):
    """`final` when Razorpay understood the request and refused it. Otherwise nobody knows
    whether it was carried out, and the same request must be sent again."""

    def __init__(self, reason: str, *, final: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.final = final


class GatewayPayment(BaseModel):
    id: str
    order_id: str | None = None
    amount: int
    currency: str
    status: str
    amount_refunded: int | None = 0


class GatewayRefund(BaseModel):
    id: str
    payment_id: str
    amount: int
    status: str


def enabled() -> bool:
    settings = get_settings()
    return bool(settings.razorpay_key_id and settings.razorpay_key_secret)


@lru_cache
def get_client() -> httpx.Client:
    return httpx.Client(timeout=8)


def create_order(amount: int, currency: str, receipt: str) -> str:
    reply = _call(
        "POST", "/orders", json={"amount": amount, "currency": currency, "receipt": receipt}
    )
    return _read(GatewayOrder, reply).id


def payments_of(order_id: str) -> list[GatewayPayment]:
    return _read(_Payments, _call("GET", f"/orders/{order_id}/payments")).items


def payment(payment_id: str) -> GatewayPayment:
    return _read(GatewayPayment, _call("GET", f"/payments/{payment_id}"))


def capture(payment_id: str, amount: int, currency: str) -> GatewayPayment:
    body = {"amount": amount, "currency": currency}
    return _read(GatewayPayment, _call("POST", f"/payments/{payment_id}/capture", json=body))


def create_refund(payment_id: str, amount: int, key: str) -> GatewayRefund:
    """The same key always means the same refund, however often it is sent."""
    reply = _call(
        "POST",
        f"/payments/{payment_id}/refund",
        json={"amount": amount, "speed": "normal"},
        headers={"X-Refund-Idempotency": key},
    )
    return _read(GatewayRefund, reply)


def refund(refund_id: str) -> GatewayRefund:
    return _read(GatewayRefund, _call("GET", f"/refunds/{refund_id}"))


def checkout_signature_is_valid(order_id: str, payment_id: str, signature: str) -> bool:
    secret = get_settings().razorpay_key_secret
    return secret is not None and _matches(
        secret.get_secret_value(), f"{order_id}|{payment_id}".encode(), signature
    )


def webhook_signature_is_valid(body: bytes, signature: str | None) -> bool:
    secret = get_settings().razorpay_webhook_secret
    return secret is not None and _matches(secret.get_secret_value(), body, signature or "")


class GatewayOrder(BaseModel):
    id: str


class _Payments(BaseModel):
    items: list[GatewayPayment]


def _matches(secret: str, message: bytes, signature: str) -> bool:
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def _call(method: str, path: str, **request: Any) -> httpx.Response:
    settings = get_settings()
    if not settings.razorpay_key_id or not settings.razorpay_key_secret:
        raise RazorpayError("Razorpay is not set up", final=False)
    keys = (settings.razorpay_key_id, settings.razorpay_key_secret.get_secret_value())
    try:
        reply = get_client().request(
            method, f"{settings.razorpay_api_url}{path}", auth=keys, **request
        )
    except httpx.HTTPError as error:
        raise RazorpayError(type(error).__name__, final=False) from error
    if reply.is_success:
        return reply
    # Wrong keys are ours to correct, and a conflict means an earlier attempt is under way.
    final = reply.is_client_error and reply.status_code not in (401, 403, 408, 409, 429)
    logger.warning("razorpay.refused", extra={"status": reply.status_code, "method": method})
    raise RazorpayError(_reason(reply), final=final)


def _reason(reply: httpx.Response) -> str:
    try:
        return str(reply.json()["error"]["description"])[:300]
    except (ValueError, KeyError, TypeError):
        return f"HTTP {reply.status_code}"


def _read[T: BaseModel](model: type[T], reply: httpx.Response) -> T:
    try:
        return model.model_validate_json(reply.content)
    except ValidationError as error:
        raise RazorpayError("Unexpected reply", final=False) from error

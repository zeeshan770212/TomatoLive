import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field

from app.api.types import errors
from app.config import get_settings
from app.errors import PayloadTooLargeError, UnauthorizedError
from app.modules.auth.dependencies import CurrentCustomer
from app.modules.payments import checkout, gateway, razorpay
from app.modules.payments.provider import verify_signature
from app.modules.payments.schemas import (
    CheckoutResponse,
    PaymentWebhookRequest,
    PaymentWebhookResponse,
    parse_event,
)
from app.modules.payments.service import process_event

router = APIRouter(prefix="/api/payments", tags=["payments"])
checkout_router = APIRouter(prefix="/api/payments", tags=["payments"])


class CheckoutRequest(BaseModel):
    order_id: uuid.UUID


class ConfirmRequest(BaseModel):
    order_id: uuid.UUID
    razorpay_payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]{1,60}$")
    razorpay_signature: str = Field(pattern=r"^[0-9a-f]{64}$")


MAX_BODY_BYTES = 64 * 1024


async def _raw_body(request: Request) -> bytes:
    """Stop reading at the limit: this endpoint is public and buffers before it verifies."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise PayloadTooLargeError("The webhook body is too large")
    return bytes(body)


@router.post(
    "/webhook",
    summary="Receive a signed payment event",
    responses=errors(401, 404, 409, 413),
    # The body is read raw, because the signature covers its exact bytes.
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": PaymentWebhookRequest.model_json_schema()}},
        }
    },
)
def webhook(
    body: Annotated[bytes, Depends(_raw_body)],
    x_signature: Annotated[
        str | None,
        Header(description='`t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`'),
    ] = None,
) -> PaymentWebhookResponse:
    """Authenticated by `X-Signature` instead of a token.

    Repeated deliveries of an event are acknowledged without being applied again. Success
    marks the order as paid; the restaurant still has to accept it.
    """
    settings = get_settings()
    signed_at = verify_signature(
        x_signature,
        body,
        settings.payment_webhook_secret.get_secret_value(),
        settings.payment_webhook_tolerance_seconds,
    )
    return process_event(parse_event(body), body, signed_at)


@router.post(
    "/razorpay/webhook",
    summary="Receive an event from Razorpay",
    responses=errors(401, 413),
    openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": {}}}}
    },
)
def razorpay_webhook(
    body: Annotated[bytes, Depends(_raw_body)],
    x_razorpay_signature: Annotated[
        str | None, Header(description="Hex HMAC-SHA256(webhook secret, raw body)")
    ] = None,
) -> PaymentWebhookResponse:
    """Handles `payment.captured`, `order.paid`, `refund.processed`, and `refund.failed`.
    Everything else is acknowledged and ignored."""
    if not razorpay.webhook_signature_is_valid(body, x_razorpay_signature):
        raise UnauthorizedError(
            "The webhook signature is missing or invalid", code="INVALID_WEBHOOK_SIGNATURE"
        )
    return gateway.receive(body)


@checkout_router.post(
    "/checkout", summary="Start paying for an order", responses=errors(401, 403, 404, 409, 503)
)
def pay(body: CheckoutRequest, customer: CurrentCustomer) -> CheckoutResponse:
    """With Razorpay, returns what its payment window needs. Without it, a mock provider
    approves the payment at once and no money moves. Safe to repeat: an order is paid once."""
    return checkout.start(customer, body.order_id)


@checkout_router.post(
    "/razorpay/confirm",
    summary="Confirm a Razorpay payment",
    responses=errors(400, 401, 403, 404),
)
def confirm(body: ConfirmRequest, customer: CurrentCustomer) -> CheckoutResponse:
    """Called when Razorpay's window reports success. The signature is checked and Razorpay is
    asked for the payment itself. `paid` is false if Razorpay has not finished with it yet."""
    return checkout.confirm(
        customer, body.order_id, body.razorpay_payment_id, body.razorpay_signature
    )

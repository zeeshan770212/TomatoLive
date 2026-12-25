import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel

from app.api.types import errors
from app.config import get_settings
from app.errors import PayloadTooLargeError
from app.modules.auth.dependencies import CurrentCustomer
from app.modules.payments import checkout
from app.modules.payments.provider import verify_signature
from app.modules.payments.schemas import (
    PaymentWebhookRequest,
    PaymentWebhookResponse,
    parse_event,
)
from app.modules.payments.service import process_event

router = APIRouter(prefix="/api/payments", tags=["payments"])
checkout_router = APIRouter(prefix="/api/payments", tags=["payments"])


class CheckoutRequest(BaseModel):
    order_id: uuid.UUID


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


@checkout_router.post(
    "/checkout", summary="Pay for an order (mock)", responses=errors(401, 403, 404, 409)
)
def pay(body: CheckoutRequest, customer: CurrentCustomer) -> PaymentWebhookResponse:
    """Stands in for the mock provider's payment page. No money moves: the server signs a
    `payment.succeeded` event and handles it exactly like one sent to the webhook.
    Paying again changes nothing."""
    return checkout.pay(customer, body.order_id)

"""The mock provider's side of a payment: it charges nothing and sends the signed event.

The event goes through the same signature check and processing as one arriving by webhook.
"""

import json
import time
import uuid

from app.api.types import to_major
from app.config import get_settings
from app.errors import ConflictError
from app.infrastructure.database import transaction
from app.models import Order
from app.modules.auth.dependencies import Principal
from app.modules.orders.access import check_access, order_not_found
from app.modules.payments.provider import sign, verify_signature
from app.modules.payments.schemas import PaymentWebhookResponse, parse_event
from app.modules.payments.service import process_event


def pay(principal: Principal, order_id: uuid.UUID) -> PaymentWebhookResponse:
    with transaction() as session:
        order = session.get(Order, order_id)
        if order is None:
            raise order_not_found()
        check_access(session, principal, order)
        if order.status == "CANCELLED":
            raise ConflictError("The order was cancelled", code="ORDER_CANCELLED")
        amount = to_major(order.total_minor)
    # One event ID per order, so paying twice is a duplicate delivery and changes nothing.
    event = {
        "id": f"checkout_{order_id}",
        "type": "payment.succeeded",
        "data": {"order_id": str(order_id), "amount": amount},
    }
    body = json.dumps(event).encode()
    settings = get_settings()
    secret = settings.payment_webhook_secret.get_secret_value()
    timestamp = str(int(time.time()))
    signed_at = verify_signature(
        f"t={timestamp},v1={sign(secret, timestamp, body)}",
        body,
        secret,
        settings.payment_webhook_tolerance_seconds,
    )
    return process_event(parse_event(body), body, signed_at)

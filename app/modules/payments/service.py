"""Applies payment events exactly once (Document 03, Section 9)."""

import hashlib
import logging
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.errors import ConflictError, InvalidInputError, NotFoundError
from app.infrastructure.database import run_in_transaction
from app.infrastructure.locks import RowLocks
from app.infrastructure.outbox import enqueue_order_event
from app.models import Order, OrderEvent, Payment, WebhookEvent
from app.modules.auth.dependencies import Principal
from app.modules.payments import razorpay
from app.modules.payments.provider import PROVIDER, to_minor
from app.modules.payments.refunds import request_refund
from app.modules.payments.schemas import PaymentWebhookRequest, PaymentWebhookResponse

logger = logging.getLogger(__name__)


def provider_for(customer: Principal, amount_minor: int) -> str:
    """Who collects the money. Evaluation accounts always use the mock provider, which their
    harness speaks for, and so do bills too small for Razorpay to charge."""
    if razorpay.enabled() and customer.session_id and amount_minor >= razorpay.MINIMUM_MINOR:
        return razorpay.PROVIDER
    return PROVIDER


def process_event(
    event: PaymentWebhookRequest, body: bytes, signed_at: int
) -> PaymentWebhookResponse:
    payload_hash = hashlib.sha256(body).hexdigest()

    def work(session: Session) -> PaymentWebhookResponse:
        if known := session.get(WebhookEvent, event.id):
            return _already_seen(known, payload_hash)

        locks = RowLocks(session)
        order = locks.order(event.data.order_id)
        if order is None:
            raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")

        claimed = session.scalar(
            insert(WebhookEvent)
            .values(
                event_id=event.id,
                provider=PROVIDER,
                event_type=event.type,
                order_id=order.id,
                payload_hash=payload_hash,
                signature_timestamp=datetime.fromtimestamp(signed_at, UTC),
                processing_status="PROCESSED",
                processed_at=func.clock_timestamp(),
            )
            .on_conflict_do_nothing()
            .returning(WebhookEvent.event_id)
        )
        record = session.get_one(WebhookEvent, event.id)
        if claimed is None:  # another delivery committed while this one waited
            return _already_seen(record, payload_hash)

        # Raising from here on rolls the event back, so a corrected delivery can succeed.
        amount = to_minor(event.data.amount)
        if amount != order.total_minor:
            raise InvalidInputError(
                "The amount does not match the order total", code="PAYMENT_AMOUNT_MISMATCH"
            )
        payment = locks.pending_payment(order.id)
        if payment is None or payment.provider != PROVIDER:
            # A payment that belongs to Razorpay can only be confirmed by Razorpay.
            record.processing_status = "IGNORED"
            record.error_code = "PAYMENT_ALREADY_SETTLED" if payment is None else "OTHER_PROVIDER"
            return PaymentWebhookResponse(processed=False, duplicate=False)

        mark_paid(session, order, payment, event.id)
        return PaymentWebhookResponse(processed=True, duplicate=False)

    return run_in_transaction(work)


def mark_paid(session: Session, order: Order, payment: Payment, reference: str) -> None:
    """The caller holds both locks and has checked that the payment was still pending."""
    now = session.scalars(select(func.clock_timestamp())).one()
    payment.status = order.payment_status = "SUCCEEDED"
    payment.succeeded_at = payment.updated_at = order.updated_at = now
    payment.provider_payment_id = reference
    order.version += 1
    session.add(
        OrderEvent(
            order_id=order.id,
            event_type="PAYMENT_SUCCEEDED",
            actor_type="PAYMENT_PROVIDER",
            details={"reference": reference, "amount_minor": payment.amount_minor},
        )
    )
    enqueue_order_event(session, order.id, "PAYMENT_SUCCEEDED")
    if order.status == "CANCELLED":
        # The money was taken, so record it, but never reopen the order.
        request_refund(session, payment)


def _already_seen(record: WebhookEvent, payload_hash: str) -> PaymentWebhookResponse:
    if record.payload_hash != payload_hash:
        logger.warning("security.webhook_event_conflict", extra={"event_id": record.event_id})
        raise ConflictError(
            "This event ID was already used with different content", code="WEBHOOK_EVENT_CONFLICT"
        )
    return PaymentWebhookResponse(processed=False, duplicate=True)

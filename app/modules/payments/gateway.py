"""Confirms Razorpay payments (Document 03, Section 9.10).

A payment is learnt of in three ways: the customer's browser returns from Razorpay, Razorpay
calls the webhook, or the worker asks. Any of them may be missing, late, or repeated, so all
of them end in `_record`, which applies a payment once.
"""

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from functools import partial
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.infrastructure.database import run_in_transaction, transaction
from app.infrastructure.locks import RowLocks
from app.models import Order, Payment, WebhookEvent
from app.modules.payments import razorpay
from app.modules.payments.razorpay import GatewayPayment, GatewayRefund, RazorpayError
from app.modules.payments.refunds import record_refund
from app.modules.payments.schemas import PaymentWebhookResponse
from app.modules.payments.service import mark_paid

logger = logging.getLogger(__name__)

BATCH = 20
# Razorpay keeps asking a bank about an unanswered payment for three days.
GIVE_UP_AFTER = timedelta(days=4)


def settle(provider_order_id: str) -> bool:
    """Ask Razorpay whether this was paid, and record it if so. Returns whether it is paid."""
    for found in razorpay.payments_of(provider_order_id):
        if found.status == "authorized" and _still_wanted(provider_order_id):
            # Normally Razorpay captures by itself, but that is a setting on the account.
            try:
                found = razorpay.capture(found.id, found.amount, found.currency)
            except RazorpayError:
                found = razorpay.payment(found.id)  # captured in the meantime, perhaps
        if found.status == "captured":
            run_in_transaction(partial(_record, found))
            return True
    return False


def check_unconfirmed() -> int:
    """For customers who paid and closed the page. Asks less often as a payment gets older."""
    age = func.clock_timestamp() - Payment.created_at
    due = (
        select(Payment.id)
        .where(
            Payment.status == "PENDING",
            Payment.provider == razorpay.PROVIDER,
            Payment.provider_order_id.is_not(None),
            Payment.created_at > func.clock_timestamp() - GIVE_UP_AFTER,
            func.coalesce(Payment.checked_at, Payment.created_at)
            < func.clock_timestamp() - func.greatest(timedelta(minutes=1), age / 4),
        )
        .order_by(Payment.created_at.desc())
        .limit(BATCH)
        .with_for_update(skip_locked=True)
    )
    with transaction() as session:
        waiting = session.scalars(
            update(Payment)
            .where(Payment.id.in_(due.scalar_subquery()))
            .values(checked_at=func.clock_timestamp())
            .returning(Payment.provider_order_id)
        ).all()
    paid = 0
    for provider_order_id in filter(None, waiting):
        try:
            paid += settle(provider_order_id)
        except RazorpayError as error:
            logger.warning("payments.check_failed", extra={"reason": error.reason})
            if not error.final:
                break  # Razorpay is unreachable; the rest would only wait for it too
    return paid


def receive(body: bytes) -> PaymentWebhookResponse:
    """Apply an event whose signature was checked. Events that do not concern an order here
    are acknowledged, because Razorpay disables a webhook that keeps failing."""
    try:
        event = json.loads(body)
        name, payload = event["event"], event["payload"]
        subject: GatewayPayment | GatewayRefund
        if name in ("payment.captured", "order.paid"):
            subject = GatewayPayment.model_validate(payload["payment"]["entity"])
        elif name in ("refund.processed", "refund.failed"):
            subject = GatewayRefund.model_validate(payload["refund"]["entity"])
        else:
            return PaymentWebhookResponse(processed=False, duplicate=False)
    except (ValueError, KeyError, TypeError, ValidationError, RecursionError) as error:
        logger.error("razorpay.event_not_understood", extra={"error_type": type(error).__name__})
        return PaymentWebhookResponse(processed=False, duplicate=False)
    digest = hashlib.sha256(body).hexdigest()
    return run_in_transaction(partial(_receive, name, subject, digest))


def _receive(
    name: str, subject: GatewayPayment | GatewayRefund, digest: str, session: Session
) -> PaymentWebhookResponse:
    # The event's own ID is in an unsigned header, so the signed content identifies it.
    event_id = f"razorpay_{digest}"
    values: dict[str, Any] = {
        "event_id": event_id,
        "provider": razorpay.PROVIDER,
        "event_type": name,
        "payload_hash": digest,
        "processing_status": "IGNORED",
        "processed_at": func.clock_timestamp(),
    }
    claimed = session.scalar(
        insert(WebhookEvent)
        .values(values)
        .on_conflict_do_nothing()
        .returning(WebhookEvent.event_id)
    )
    if claimed is None:
        return PaymentWebhookResponse(processed=False, duplicate=True)
    order_id = (
        _record(subject, session)
        if isinstance(subject, GatewayPayment)
        else record_refund(session, subject, failed=name == "refund.failed")
    )
    if order_id:
        record = session.get_one(WebhookEvent, event_id)
        record.processing_status, record.order_id = "PROCESSED", order_id
    return PaymentWebhookResponse(processed=order_id is not None, duplicate=False)


def _record(found: GatewayPayment, session: Session) -> uuid.UUID | None:
    """Returns the order if this changed it."""
    if found.order_id is None or found.status != "captured":
        return None
    order_id = session.scalar(
        select(Payment.order_id).where(
            Payment.provider == razorpay.PROVIDER, Payment.provider_order_id == found.order_id
        )
    )
    if order_id is None:
        return None
    locks = RowLocks(session)
    order = locks.order(order_id)
    payment = locks.pending_payment(order_id)
    if order is None or payment is None or payment.provider_order_id != found.order_id:
        return None
    if (found.amount, found.currency) != (payment.amount_minor, payment.currency):
        logger.error("payments.amount_mismatch", extra={"order_id": order_id})
        return None
    mark_paid(session, order, payment, found.id)
    return order_id


def _still_wanted(provider_order_id: str) -> bool:
    """Money for a cancelled order is left uncaptured, and Razorpay gives it back."""
    with transaction() as session:
        status = session.scalar(
            select(Order.status)
            .join(Payment, Payment.order_id == Order.id)
            .where(Payment.provider_order_id == provider_order_id)
        )
    return status is not None and status != "CANCELLED"

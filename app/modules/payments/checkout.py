"""Where a customer pays: in Razorpay's window, or at once if the mock provider is in use.

The mock provider charges nothing. Its event goes through the same signature check and
processing as one arriving by webhook.
"""

import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import partial

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.types import to_major
from app.config import get_settings
from app.errors import BadRequestError, ConflictError, DependencyUnavailableError
from app.infrastructure.database import run_in_transaction, transaction
from app.infrastructure.locks import RowLocks
from app.models import Order, Payment, User
from app.modules.auth.dependencies import Principal
from app.modules.orders.access import check_access, order_not_found
from app.modules.payments import razorpay
from app.modules.payments.gateway import settle
from app.modules.payments.provider import sign, verify_signature
from app.modules.payments.razorpay import RazorpayError
from app.modules.payments.schemas import CheckoutResponse, RazorpayCheckout, parse_event
from app.modules.payments.service import process_event, provider_for

logger = logging.getLogger(__name__)


def start(principal: Principal, order_id: uuid.UUID) -> CheckoutResponse:
    with transaction() as session:
        order, payment = _load(session, principal, order_id)
        if order.status == "CANCELLED":
            raise ConflictError("The order was cancelled", code="ORDER_CANCELLED")
        if payment.status != "PENDING":
            return CheckoutResponse(paid=True)
        customer = session.get_one(User, order.customer_id)
        deadline = order.created_at + timedelta(
            minutes=get_settings().order_payment_timeout_minutes
        )
    # Decided again, because the order may be older than the Razorpay keys.
    if razorpay.PROVIDER not in (payment.provider, provider_for(principal, payment.amount_minor)):
        _pay_mock(order)
        return CheckoutResponse(paid=True)
    try:
        # They may have paid already without the browser telling us; never ask for it twice.
        if payment.provider_order_id and settle(payment.provider_order_id):
            return CheckoutResponse(paid=True)
        provider_order_id = payment.provider_order_id or run_in_transaction(
            partial(
                _keep,
                order_id,
                razorpay.create_order(payment.amount_minor, payment.currency, str(payment.id)),
            )
        )
    except RazorpayError as error:
        raise _unavailable(error) from error
    return CheckoutResponse(
        paid=False,
        razorpay=RazorpayCheckout(
            key_id=get_settings().razorpay_key_id or "",
            order_id=provider_order_id,
            amount=payment.amount_minor,
            currency=payment.currency,
            seconds_left=max(60, int((deadline - datetime.now(UTC)).total_seconds())),
            name=customer.full_name,
            email=customer.email,
            phone=customer.phone,
        ),
    )


def confirm(
    principal: Principal, order_id: uuid.UUID, payment_id: str, signature: str
) -> CheckoutResponse:
    """The browser came back from Razorpay. Its word alone is not enough."""
    with transaction() as session:
        _, payment = _load(session, principal, order_id)
    if payment.provider_order_id is None or not razorpay.checkout_signature_is_valid(
        payment.provider_order_id, payment_id, signature
    ):
        logger.warning("security.payment_signature_invalid", extra={"order_id": order_id})
        raise BadRequestError("The payment could not be verified", code="INVALID_PAYMENT_SIGNATURE")
    try:
        return CheckoutResponse(
            paid=payment.status != "PENDING" or settle(payment.provider_order_id)
        )
    except RazorpayError as error:
        # The payment is genuine; the webhook or the worker will record it.
        logger.warning("payments.confirmation_delayed", extra={"reason": error.reason})
        return CheckoutResponse(paid=False)


def _load(session: Session, principal: Principal, order_id: uuid.UUID) -> tuple[Order, Payment]:
    order = session.get(Order, order_id)
    if order is None:
        raise order_not_found()
    check_access(session, principal, order)
    newest = select(Payment).where(Payment.order_id == order_id)
    payment = session.scalars(newest.order_by(Payment.created_at.desc()).limit(1)).one()
    return order, payment


def _keep(order_id: uuid.UUID, provider_order_id: str, session: Session) -> str:
    """Two tabs may start paying at once. Both must use the same Razorpay order, because
    Razorpay lets each be paid only once."""
    locks = RowLocks(session)
    order = locks.order(order_id)
    payment = locks.pending_payment(order_id)
    if order is None or order.status == "CANCELLED" or payment is None:
        raise ConflictError("The order can no longer be paid", code="ORDER_CANCELLED")
    if payment.provider_order_id is None:
        payment.provider = razorpay.PROVIDER
        payment.provider_order_id = provider_order_id
    return payment.provider_order_id


def _unavailable(error: RazorpayError) -> DependencyUnavailableError:
    logger.error("payments.unavailable", extra={"reason": error.reason})
    return DependencyUnavailableError(
        "Payments are not available right now. Please try again in a minute.",
        code="PAYMENTS_UNAVAILABLE",
    )


def _pay_mock(order: Order) -> None:
    # One event ID per order, so paying twice is a duplicate delivery and changes nothing.
    event = {
        "id": f"checkout_{order.id}",
        "type": "payment.succeeded",
        "data": {"order_id": str(order.id), "amount": to_major(order.total_minor)},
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
    process_event(parse_event(body), body, signed_at)

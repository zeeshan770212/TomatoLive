"""Gives the money back for cancelled orders (Document 03, Section 9.11).

Cancelling marks the payment in the same transaction, so a refund cannot be forgotten. The
worker then carries it out. Each try uses the same idempotency key until Razorpay has given a
final answer, so repeating one after a crash or a timeout never pays twice.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.errors import ConflictError, NotFoundError
from app.infrastructure.database import run_in_transaction, transaction
from app.infrastructure.locks import RowLocks
from app.infrastructure.outbox import enqueue_order_event
from app.models import Order, OrderEvent, Payment
from app.modules.payments import razorpay
from app.modules.payments.razorpay import GatewayRefund, RazorpayError

logger = logging.getLogger(__name__)

BATCH = 20


@dataclass(frozen=True)
class _Due:
    payment_id: str
    amount: int
    refund_id: str | None
    key: str


def refund(order_id: uuid.UUID) -> bool:
    """Try once. Returns False if Razorpay could not be asked; `refund_due` tries again."""
    due = run_in_transaction(partial(_begin, order_id))
    if due is None:
        return True
    try:
        if due.refund_id:
            result = razorpay.refund(due.refund_id)
        else:
            result = razorpay.create_refund(due.payment_id, due.amount, due.key)
    except RazorpayError as error:
        try:
            if not error.final:
                raise
            # Refused, perhaps because staff already refunded it on Razorpay's own dashboard.
            returned = razorpay.payment(due.payment_id).amount_refunded or 0
        except RazorpayError as unavailable:
            logger.warning(
                "payments.refund_delayed",
                extra={"order_id": order_id, "reason": unavailable.reason},
            )
            return False
        run_in_transaction(
            partial(
                _finish,
                order_id,
                due.refund_id,
                None if returned >= due.amount else error.reason,
            )
        )
        return True
    if result.status == "processed":
        run_in_transaction(partial(_finish, order_id, result.id, None))
    elif result.status == "failed":
        run_in_transaction(partial(_finish, order_id, result.id, "Razorpay could not refund it"))
    else:
        run_in_transaction(partial(_remember, order_id, result.id))
    return True


def refund_due() -> None:
    """Picks up refunds that were interrupted or that Razorpay is still working on."""
    age = func.clock_timestamp() - Payment.refund_requested_at
    with transaction() as session:
        waiting = session.scalars(
            select(Payment.order_id)
            .where(
                Payment.refund_status == "PENDING",
                or_(
                    Payment.checked_at.is_(None),
                    Payment.checked_at
                    < func.clock_timestamp()
                    - func.least(func.greatest(timedelta(minutes=1), age / 4), timedelta(hours=6)),
                ),
            )
            .order_by(Payment.refund_requested_at)
            .limit(BATCH)
        ).all()
    for order_id in waiting:
        if not refund(order_id):
            break


def retry(session: Session, payment_id: uuid.UUID) -> Payment:
    """Staff ask for another try after a refusal. Only then is it a new refund to Razorpay."""
    order_id = session.scalar(select(Payment.order_id).where(Payment.id == payment_id))
    locks = RowLocks(session)
    order = locks.order(order_id) if order_id else None
    payment = locks.settled_payment(order.id) if order else None
    if payment is None or payment.id != payment_id or payment.refund_status is None:
        raise NotFoundError("Refund not found", code="REFUND_NOT_FOUND")
    if payment.refund_status != "FAILED":
        raise ConflictError("Only a failed refund can be tried again", code="REFUND_NOT_FAILED")
    payment.refund_retries += 1
    payment.refund_id = None
    request_refund(session, payment)
    return payment


def request_refund(session: Session, payment: Payment) -> None:
    """The caller holds the locks of the order and the payment."""
    payment.refund_status = "PENDING"
    payment.refund_requested_at = session.scalars(select(func.clock_timestamp())).one()
    payment.refund_error = payment.checked_at = None
    enqueue_order_event(session, payment.order_id, "REFUND_REQUIRED")


def record_refund(session: Session, found: GatewayRefund, *, failed: bool) -> uuid.UUID | None:
    """What Razorpay reports, including refunds that staff made on its dashboard."""
    order_id = session.scalar(
        select(Payment.order_id).where(
            Payment.provider == razorpay.PROVIDER, Payment.provider_payment_id == found.payment_id
        )
    )
    if order_id is None:
        return None
    order, payment = _locked(session, order_id)
    if payment is None or payment.status != "SUCCEEDED" or found.amount < payment.amount_minor:
        return None
    if failed:
        # An earlier try may be reported late, after staff started another.
        if payment.refund_status != "PENDING" or payment.refund_id not in (None, found.id):
            return None
        _fail(payment, found.id, "Razorpay could not refund it")
    else:
        _succeed(session, order, payment, found.id)
    return order_id


def _begin(order_id: uuid.UUID, session: Session) -> _Due | None:
    order, payment = _locked(session, order_id)
    if payment is None or payment.refund_status != "PENDING":
        return None
    if payment.provider != razorpay.PROVIDER:  # no money was taken
        _succeed(session, order, payment, None)
        return None
    payment.checked_at = session.scalars(select(func.clock_timestamp())).one()
    return _Due(
        payment.provider_payment_id or "",
        payment.amount_minor,
        payment.refund_id,
        f"{payment.id}-{payment.refund_retries}",
    )


def _finish(
    order_id: uuid.UUID, refund_id: str | None, problem: str | None, session: Session
) -> None:
    order, payment = _locked(session, order_id)
    if payment is None or payment.refund_status != "PENDING":
        return
    if problem is None:
        _succeed(session, order, payment, refund_id)
    else:
        _fail(payment, refund_id, problem)


def _remember(order_id: uuid.UUID, refund_id: str, session: Session) -> None:
    _, payment = _locked(session, order_id)
    if payment and payment.refund_status == "PENDING":
        payment.refund_id = refund_id


def _locked(session: Session, order_id: uuid.UUID) -> tuple[Order, Payment | None]:
    locks = RowLocks(session)
    order = locks.order(order_id)
    assert order is not None  # orders are never deleted
    return order, locks.settled_payment(order_id)


def _succeed(session: Session, order: Order, payment: Payment, refund_id: str | None) -> None:
    now = session.scalars(select(func.clock_timestamp())).one()
    payment.status = order.payment_status = "REFUNDED"
    payment.refund_status = "PROCESSED"
    payment.refund_requested_at = payment.refund_requested_at or now
    payment.refunded_at = payment.updated_at = order.updated_at = now
    payment.refund_id = refund_id or payment.refund_id
    payment.refund_error = None
    order.version += 1
    session.add(
        OrderEvent(
            order_id=order.id,
            event_type="PAYMENT_REFUNDED",
            actor_type="PAYMENT_PROVIDER",
            details={"refund_id": payment.refund_id, "amount_minor": payment.amount_minor},
        )
    )


def _fail(payment: Payment, refund_id: str | None, problem: str) -> None:
    payment.refund_status = "FAILED"
    payment.refund_id = refund_id
    payment.refund_error = problem
    logger.error("operations.refund_failed", extra={"order_id": payment.order_id})

"""A rider's side of dispatch: listing offers and accepting one (Document 04, Section 11)."""

import logging
import uuid
from dataclasses import dataclass

from prometheus_client import Counter, Histogram
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ConflictError, NotFoundError
from app.infrastructure.database import run_in_transaction, transaction
from app.infrastructure.locks import RowLocks
from app.infrastructure.outbox import enqueue_order_event
from app.models import Assignment, DispatchOffer, OrderEvent
from app.modules.dispatch.sessions import close_offer, database_now, search_again

logger = logging.getLogger(__name__)

ASSIGNED = Histogram(
    "dispatch_assignment_latency_seconds",
    "Time from READY to an accepted offer",
    buckets=(0.5, 1, 2, 3, 5, 10, 20, 30, 45, 60, 120, 300),
)
CONFLICTS = Counter("dispatch_assignment_conflict_total", "Refused acceptances", ["code"])


@dataclass(frozen=True)
class Accepted:
    offer_id: uuid.UUID
    order_id: uuid.UUID
    assignment_id: uuid.UUID


def open_offers(rider_id: uuid.UUID) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(offer_id, order_id) of every offer the rider can still accept, oldest first."""
    with transaction() as session:
        rows = session.execute(
            select(DispatchOffer.id, DispatchOffer.order_id)
            .where(
                DispatchOffer.rider_id == rider_id,
                DispatchOffer.status == "PENDING",
                DispatchOffer.expires_at > func.clock_timestamp(),
            )
            .order_by(DispatchOffer.offered_at)
        )
        return [(row[0], row[1]) for row in rows]


def accept_offer(rider_id: uuid.UUID, offer_id: uuid.UUID, user_id: uuid.UUID) -> Accepted:
    """Assign the order to the rider, or raise a conflict.

    Everything that could make this unsafe is checked while holding the order, session, offer,
    and rider rows. Two unique indexes and a CHECK constraint back that up. Redis is not
    involved: a rider who can send this request is evidently online.
    """

    def work(session: Session) -> Accepted | ConflictError:
        order_id = session.scalar(
            select(DispatchOffer.order_id).where(
                DispatchOffer.id == offer_id, DispatchOffer.rider_id == rider_id
            )
        )
        if order_id is None:
            raise NotFoundError("Offer not found", code="OFFER_NOT_FOUND")

        locks = RowLocks(session)
        order = locks.order(order_id)
        dispatch = locks.dispatch_session(order_id)
        offer = locks.offer(offer_id)
        assignment = locks.active_assignment(order_id)
        rider = locks.rider(rider_id)
        assert order and dispatch and offer and rider  # foreign keys guarantee these

        if offer.status == "EXPIRED":
            return _expired()
        if offer.status != "PENDING":
            return ConflictError(
                "This offer is no longer available",
                code="OFFER_NOT_AVAILABLE",
                details={"offer_status": offer.status},
            )
        if assignment is not None:
            return ConflictError("The order already has a rider", code="ORDER_ALREADY_ASSIGNED")
        if order.status != "READY" or dispatch.status != "OFFER_PENDING":
            return ConflictError("This offer is no longer available", code="OFFER_NOT_AVAILABLE")

        now = database_now(session)
        # From here a refusal also closes the offer and lets the search continue. It is
        # returned, not raised, because raising would roll that back.
        if offer.expires_at <= now:
            close_offer(offer, "EXPIRED", now, None)
            search_again(session, dispatch, now)
            return _expired()
        if not rider.is_enabled or not rider.is_accepting_orders:
            close_offer(offer, "REJECTED", now, "RIDER_UNAVAILABLE")
            search_again(session, dispatch, now)
            return ConflictError("You cannot accept orders now", code="RIDER_UNAVAILABLE")
        if rider.active_order_count >= rider.capacity:
            close_offer(offer, "REJECTED", now, "CAPACITY_REACHED")
            search_again(session, dispatch, now)
            return ConflictError(
                "You are already carrying as many orders as you can", code="RIDER_CAPACITY_REACHED"
            )

        close_offer(offer, "ACCEPTED", now, None)
        rider.active_order_count += 1
        dispatch.status = "ASSIGNED"
        dispatch.next_attempt_at = None
        order.updated_at = now
        assigned = Assignment(order_id=order_id, rider_id=rider_id, assigned_at=now)
        session.add(assigned)
        session.add(
            OrderEvent(
                order_id=order_id,
                event_type="RIDER_ASSIGNED",
                actor_user_id=user_id,
                actor_type="RIDER",
                details={
                    "offer_id": str(offer_id),
                    "distance_m": offer.distance_m,
                    "surge": offer.is_surge,
                }
                | (
                    {"batched_with": str(offer.batched_with_order_id)}
                    if offer.batched_with_order_id
                    else {}
                ),
            )
        )
        enqueue_order_event(session, order_id, "RIDER_ASSIGNED", rider_id=str(rider_id))
        session.flush()
        if order.ready_at:
            ASSIGNED.observe((now - order.ready_at).total_seconds())
        return Accepted(offer_id, order_id, assigned.id)

    result = run_in_transaction(work)
    if isinstance(result, ConflictError):
        CONFLICTS.labels(result.code).inc()
        logger.info(
            "dispatch.assignment_conflict",
            extra={"offer_id": offer_id, "rider_id": rider_id, "code": result.code},
        )
        raise result
    logger.info(
        "dispatch.offer_accepted",
        extra={"order_id": result.order_id, "offer_id": offer_id, "rider_id": rider_id},
    )
    return result


def _expired() -> ConflictError:
    return ConflictError("This offer has expired", code="OFFER_EXPIRED")

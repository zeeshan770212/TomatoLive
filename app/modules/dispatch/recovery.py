"""Periodic work that keeps orders moving when riders do not answer or jobs are lost."""

import logging
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.infrastructure.database import run_in_transaction, transaction
from app.infrastructure.locks import RowLocks
from app.models import DispatchOffer, DispatchSession
from app.modules.dispatch.sessions import close_offer, database_now, search_again

logger = logging.getLogger(__name__)

BATCH = 200


def expire_offers() -> int:
    """Close overdue offers and continue each search. Returns how many were closed."""
    with transaction() as session:
        overdue = session.execute(
            select(DispatchOffer.id, DispatchOffer.order_id)
            .where(
                DispatchOffer.status == "PENDING",
                DispatchOffer.expires_at <= func.clock_timestamp(),
            )
            .order_by(DispatchOffer.expires_at)
            .limit(BATCH)
        ).all()
    # One transaction each, so a rider accepting another offer never waits for the batch.
    return sum(_expire(offer_id, order_id) for offer_id, order_id in overdue)


def _expire(offer_id: uuid.UUID, order_id: uuid.UUID) -> bool:
    def work(session: Session) -> bool:
        # The same rows in the same order as acceptance, so exactly one of them wins.
        locks = RowLocks(session)
        order = locks.order(order_id)
        dispatch = locks.dispatch_session(order_id)
        offer = locks.offer(offer_id)
        assert order and dispatch and offer
        now = database_now(session)
        if offer.status != "PENDING" or offer.expires_at > now:
            return False
        close_offer(offer, "EXPIRED", now, None)
        if order.status == "READY" and dispatch.status == "OFFER_PENDING":
            search_again(session, dispatch, now)
        logger.info(
            "dispatch.offer_expired",
            extra={"order_id": order_id, "offer_id": offer_id, "rider_id": offer.rider_id},
        )
        return True

    return run_in_transaction(work)


def resume_searches() -> int:
    """Restart searches that ended without a rider, and any whose job was lost."""
    with transaction() as session:
        now = database_now(session)
        # Only the session is locked, not the order first as elsewhere. That cannot deadlock:
        # SKIP LOCKED never waits, and cancelling the order would change this same row.
        due = session.scalars(
            select(DispatchSession)
            .where(
                DispatchSession.status.in_(("SEARCHING", "EXHAUSTED")),
                DispatchSession.next_attempt_at <= now,
            )
            .order_by(DispatchSession.next_attempt_at)
            .limit(BATCH)
            .with_for_update(skip_locked=True)
        ).all()
        for dispatch in due:
            search_again(session, dispatch, now)
        return len(due)


# Each query counts rows that must not exist.
INVARIANTS = {
    "order_with_two_riders": """
        SELECT count(*) FROM (SELECT 1 FROM rider_assignments
        WHERE status IN ('ASSIGNED', 'PICKED_UP') GROUP BY order_id HAVING count(*) > 1) x""",
    "rider_over_capacity": """
        SELECT count(*) FROM riders r WHERE r.capacity < (SELECT count(*) FROM rider_assignments a
        WHERE a.rider_id = r.id AND a.status IN ('ASSIGNED', 'PICKED_UP'))""",
    "wrong_active_order_count": """
        SELECT count(*) FROM riders r WHERE r.active_order_count <> (SELECT count(*)
        FROM rider_assignments a
        WHERE a.rider_id = r.id AND a.status IN ('ASSIGNED', 'PICKED_UP'))""",
    "order_accepted_twice": """
        SELECT count(*) FROM (SELECT 1 FROM dispatch_offers WHERE status = 'ACCEPTED'
        GROUP BY order_id HAVING count(*) > 1) x""",
    "accepted_after_deadline": """
        SELECT count(*) FROM dispatch_offers
        WHERE status = 'ACCEPTED' AND responded_at >= expires_at""",
    "accepted_without_assignment": """
        SELECT count(*) FROM dispatch_offers o WHERE o.status = 'ACCEPTED' AND NOT EXISTS (
        SELECT 1 FROM rider_assignments a
        WHERE a.order_id = o.order_id AND a.rider_id = o.rider_id)""",
    "assignment_on_closed_order": """
        SELECT count(*) FROM rider_assignments a JOIN orders o ON o.id = a.order_id
        WHERE a.status IN ('ASSIGNED', 'PICKED_UP') AND o.status IN ('DELIVERED', 'CANCELLED')""",
    "session_disagrees_with_offer": """
        SELECT count(*) FROM dispatch_sessions s WHERE (s.status = 'OFFER_PENDING') <> EXISTS (
        SELECT 1 FROM dispatch_offers o WHERE o.order_id = s.order_id AND o.status = 'PENDING')""",
    "ready_order_without_session": """
        SELECT count(*) FROM orders o WHERE o.status = 'READY' AND NOT EXISTS (
        SELECT 1 FROM dispatch_sessions s WHERE s.order_id = o.id)""",
}


def find_violations() -> dict[str, int]:
    """Broken invariants and how many rows break them. Reported, never repaired silently."""
    with transaction() as session:
        counts = {name: session.scalar(text(sql)) or 0 for name, sql in INVARIANTS.items()}
    violations = {name: count for name, count in counts.items() if count}
    if violations:
        logger.error("dispatch.invariant_violated", extra=violations)
    return violations

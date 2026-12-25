"""Dispatch session state shared by the search, acceptance, and recovery code."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.infrastructure.outbox import enqueue_order_event
from app.models import DispatchOffer, DispatchSession

# A SEARCHING session that nobody has worked on for this long has lost its job, for example
# because Redis was wiped. Recovery then sends another.
LOST_JOB_AFTER = timedelta(seconds=30)


def open_session(session: Session, order_id: uuid.UUID, now: datetime) -> None:
    session.add(
        DispatchSession(
            order_id=order_id,
            search_radius_m=get_settings().dispatch_initial_radius_m,
            next_attempt_at=now + LOST_JOB_AFTER,
        )
    )


def search_again(session: Session, dispatch: DispatchSession, now: datetime) -> None:
    """Return to searching. The new job commits together with the state that needs it."""
    dispatch.status = "SEARCHING"
    dispatch.next_attempt_at = now + LOST_JOB_AFTER
    enqueue_order_event(session, dispatch.order_id, "DISPATCH_RETRY")


def close_offer(offer: DispatchOffer, status: str, now: datetime, reason: str | None) -> None:
    offer.status = status
    offer.responded_at = now
    offer.rejection_reason = reason


def database_now(session: Session) -> datetime:
    """Current database time. Read it after taking locks: waiting for them takes time."""
    now: datetime = session.scalars(select(func.clock_timestamp())).one()
    return now

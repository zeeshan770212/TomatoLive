"""Row locks in the canonical order (Document 04, Section 16.2).

Every transaction taking locks in the same order cannot deadlock on them. RowLocks raises
as soon as code asks for a lock out of order, so a mistake fails in the first test that
runs it rather than as a rare deadlock under load.

Finish Redis and other network calls before taking the first lock.
"""

import uuid
from collections.abc import Iterable, Sequence
from enum import IntEnum

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.models import (
    ACTIVE_ASSIGNMENT,
    Assignment,
    DispatchOffer,
    DispatchSession,
    Order,
    Payment,
    Rider,
)


class LockOrderError(RuntimeError):
    pass


class _Rank(IntEnum):
    ORDER = 1
    PAYMENT = 2
    SESSION = 3
    OFFER = 4
    ASSIGNMENT = 5
    RIDER = 6


class RowLocks:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._held = 0

    def order(self, order_id: uuid.UUID) -> Order | None:
        return self._one(_Rank.ORDER, select(Order).where(Order.id == order_id))

    def pending_payment(self, order_id: uuid.UUID) -> Payment | None:
        return self._one(
            _Rank.PAYMENT,
            select(Payment)
            .where(Payment.order_id == order_id, Payment.status == "PENDING")
            .order_by(Payment.created_at.desc())
            .limit(1),
        )

    def settled_payment(self, order_id: uuid.UUID) -> Payment | None:
        return self._one(
            _Rank.PAYMENT,
            select(Payment).where(
                Payment.order_id == order_id, Payment.status.in_(("SUCCEEDED", "REFUNDED"))
            ),
        )

    def dispatch_session(self, order_id: uuid.UUID) -> DispatchSession | None:
        return self._one(
            _Rank.SESSION, select(DispatchSession).where(DispatchSession.order_id == order_id)
        )

    def offer(self, offer_id: uuid.UUID) -> DispatchOffer | None:
        return self._one(_Rank.OFFER, select(DispatchOffer).where(DispatchOffer.id == offer_id))

    def pending_offer(self, order_id: uuid.UUID) -> DispatchOffer | None:
        return self._one(
            _Rank.OFFER,
            select(DispatchOffer).where(
                DispatchOffer.order_id == order_id, DispatchOffer.status == "PENDING"
            ),
        )

    def active_assignment(self, order_id: uuid.UUID) -> Assignment | None:
        return self._one(
            _Rank.ASSIGNMENT,
            select(Assignment).where(
                Assignment.order_id == order_id, Assignment.status.in_(ACTIVE_ASSIGNMENT)
            ),
        )

    def rider(self, rider_id: uuid.UUID) -> Rider | None:
        return next(iter(self.riders([rider_id])), None)

    def riders(self, rider_ids: Iterable[uuid.UUID]) -> Sequence[Rider]:
        """Lock all riders in one call; a second call could not keep them sorted."""
        if self._held >= _Rank.RIDER:
            raise LockOrderError("rider rows must be locked in a single call")
        self._enter(_Rank.RIDER)
        query = select(Rider).where(Rider.id.in_(set(rider_ids))).order_by(Rider.id)
        return self._session.scalars(self._lock(query)).all()

    def _one[T](self, rank: _Rank, query: Select[tuple[T]]) -> T | None:
        self._enter(rank)
        return self._session.scalars(self._lock(query)).one_or_none()

    def _enter(self, rank: _Rank) -> None:
        if rank < self._held:
            raise LockOrderError(f"{rank.name} requested after {_Rank(self._held).name}")
        self._held = rank

    @staticmethod
    def _lock[T](query: Select[tuple[T]]) -> Select[tuple[T]]:
        # populate_existing: a row read earlier must be refreshed once the lock is held.
        return query.with_for_update().execution_options(populate_existing=True)

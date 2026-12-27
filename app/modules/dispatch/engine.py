"""Finds the nearest rider with room and offers them the order (Document 04, Sections 8 to 10).

Redis suggests who is near; PostgreSQL decides who may be offered what. The search holds no
locks. Each offer is then made in its own short transaction, which checks everything again.
"""

import logging
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.infrastructure.database import run_in_transaction, transaction
from app.infrastructure.locks import RowLocks
from app.models import DispatchOffer, DispatchSession, Order, Restaurant, Rider
from app.modules.dispatch.batching import partners, still_collecting
from app.modules.dispatch.sessions import database_now
from app.modules.dispatch.surge import is_surging
from app.modules.locations.store import NearbyRider, nearby_online

logger = logging.getLogger(__name__)


class Outcome(StrEnum):
    OFFERED = "offered"
    NO_RIDER = "no_rider"
    NOT_NEEDED = "not_needed"
    RIDER_BUSY = "rider_busy"


@dataclass(frozen=True)
class _Search:
    round: int
    lat: float
    lng: float
    already_tried: frozenset[uuid.UUID]


def dispatch(order_id: uuid.UUID) -> Outcome:
    """Offer the order to one rider, or schedule another search. Safe to run repeatedly."""
    search = _load_search(order_id)
    if search is None:
        return Outcome.NOT_NEEDED
    surge = is_surging(search.lat, search.lng)
    for partner in partners(order_id, search.already_tried, surge):
        outcome = make_offer(order_id, search.round, partner.rider, partner.order_id, surge)
        if outcome is not Outcome.RIDER_BUSY:
            return outcome
    for candidates in _candidates(search.lat, search.lng, surge):
        untried = [c for c in candidates if c.rider_id not in search.already_tried]
        for candidate in _with_room(untried):
            outcome = make_offer(order_id, search.round, candidate, surge=surge)
            if outcome is not Outcome.RIDER_BUSY:
                return outcome
    return _end_round(order_id, search.round)


def _load_search(order_id: uuid.UUID) -> _Search | None:
    with transaction() as session:
        row = session.execute(
            select(DispatchSession.search_round, Restaurant.latitude, Restaurant.longitude)
            .join(Order, Order.id == DispatchSession.order_id)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(
                Order.id == order_id,
                Order.status == "READY",
                DispatchSession.status == "SEARCHING",
            )
        ).one_or_none()
        if row is None:
            return None
        search_round, lat, lng = row
        tried = session.scalars(
            select(DispatchOffer.rider_id).where(
                DispatchOffer.order_id == order_id, DispatchOffer.search_round == search_round
            )
        )
        return _Search(search_round, lat, lng, frozenset(tried))


def _candidates(lat: float, lng: float, surge: bool) -> Iterator[list[NearbyRider]]:
    """Online riders in batches, nearest first, widening the radius up to the maximum."""
    settings = get_settings()
    radius, limit = settings.dispatch_initial_radius_m, settings.dispatch_candidate_batch_size
    furthest = settings.dispatch_max_radius_m
    if surge:
        furthest = max(furthest, settings.dispatch_surge_max_radius_m)
    seen: set[uuid.UUID] = set()
    while True:
        found = nearby_online(lat, lng, radius, limit)
        # Equal distances are ordered by ID, so repeated searches agree.
        batch = [c for c in found if c.rider_id not in seen]
        yield sorted(batch, key=lambda c: (c.distance_m, c.rider_id))
        seen.update(c.rider_id for c in batch)
        if len(found) == limit:
            limit *= 2  # there may be more riders inside this radius
        elif radius < furthest:
            wider = int(radius * settings.dispatch_radius_expansion_factor)
            radius = min(max(wider, radius + 1), furthest)
        else:
            return


def _with_room(candidates: Sequence[NearbyRider]) -> list[NearbyRider]:
    """Drop riders who clearly cannot take an order. Only a filter: nothing is locked."""
    if not candidates:
        return []
    with transaction() as session:
        eligible = set(
            session.scalars(
                select(Rider.id).where(
                    Rider.id.in_([c.rider_id for c in candidates]),
                    Rider.is_enabled,
                    Rider.is_accepting_orders,
                    Rider.active_order_count + _open_offers(Rider.id) < Rider.capacity,
                )
            )
        )
    return [c for c in candidates if c.rider_id in eligible]


def _open_offers(rider_id: object) -> object:
    """Unexpired offers hold a slot, so a burst of orders spreads across riders."""
    return (
        select(func.count())
        .where(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == "PENDING",
            DispatchOffer.expires_at > func.clock_timestamp(),
        )
        .scalar_subquery()
    )


def make_offer(
    order_id: uuid.UUID,
    search_round: int,
    candidate: NearbyRider,
    batched_with: uuid.UUID | None = None,
    surge: bool = False,
) -> Outcome:
    def work(session: Session) -> Outcome:
        locks = RowLocks(session)
        order = locks.order(order_id)
        dispatch = locks.dispatch_session(order_id)
        # Another worker may have got here first. OFFER_PENDING, ASSIGNED, and CANCELLED all
        # mean this job has nothing left to do.
        if (
            order is None
            or dispatch is None
            or order.status != "READY"
            or dispatch.status != "SEARCHING"
            or dispatch.search_round != search_round
        ):
            return Outcome.NOT_NEEDED

        # Two workers offering this rider different orders queue up on this lock, so the
        # second one counts the first one's offer.
        rider = locks.rider(candidate.rider_id)
        if rider is None or not rider.is_enabled or not rider.is_accepting_orders:
            return Outcome.RIDER_BUSY
        open_offers = session.scalar(select(_open_offers(rider.id))) or 0  # type: ignore[call-overload]
        if rider.active_order_count + open_offers >= rider.capacity:
            return Outcome.RIDER_BUSY
        if batched_with and not still_collecting(session, rider.id, batched_with):
            return Outcome.RIDER_BUSY  # they left with the first order meanwhile

        now = database_now(session)
        dispatch.attempt_count += 1
        dispatch.status = "OFFER_PENDING"
        dispatch.last_attempt_at = now
        dispatch.next_attempt_at = None
        dispatch.last_error_code = None
        offer = DispatchOffer(
            order_id=order_id,
            rider_id=rider.id,
            search_round=search_round,
            sequence_no=dispatch.attempt_count,
            distance_m=candidate.distance_m,
            batched_with_order_id=batched_with,
            is_surge=surge,
            offered_at=now,
            expires_at=now + timedelta(seconds=get_settings().dispatch_offer_timeout_seconds),
        )
        session.add(offer)
        session.flush()
        logger.info(
            "dispatch.offer_created",
            extra={
                "order_id": order_id,
                "offer_id": offer.id,
                "rider_id": rider.id,
                "sequence_no": offer.sequence_no,
                "distance_m": offer.distance_m,
                "batched_with": batched_with,
                "surge": surge,
            },
        )
        return Outcome.OFFERED

    return run_in_transaction(work)


def _end_round(order_id: uuid.UUID, search_round: int) -> Outcome:
    """Everyone in range is full or was asked. Try them all again after a short wait."""
    settings = get_settings()

    def work(session: Session) -> Outcome:
        locks = RowLocks(session)
        order = locks.order(order_id)
        dispatch = locks.dispatch_session(order_id)
        if (
            order is None
            or dispatch is None
            or order.status != "READY"
            or dispatch.status != "SEARCHING"
            or dispatch.search_round != search_round
        ):
            return Outcome.NOT_NEEDED
        now = database_now(session)
        dispatch.status = "EXHAUSTED"
        dispatch.search_round += 1
        dispatch.search_radius_m = settings.dispatch_max_radius_m
        dispatch.last_attempt_at = now
        dispatch.next_attempt_at = now + timedelta(
            seconds=settings.dispatch_no_candidate_retry_seconds
        )
        dispatch.last_error_code = "NO_ELIGIBLE_CANDIDATE"
        logger.info("dispatch.no_candidate", extra={"order_id": order_id, "round": search_round})
        return Outcome.NO_RIDER

    return run_in_transaction(work)

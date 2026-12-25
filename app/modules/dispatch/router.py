import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.types import errors
from app.errors import ForbiddenError
from app.modules.auth.dependencies import Principal, require
from app.modules.dispatch import dashboard, offers

router = APIRouter(prefix="/api/riders", tags=["riders"])


class Offer(BaseModel):
    offer_id: uuid.UUID
    order_id: uuid.UUID


class RiderOffersResponse(BaseModel):
    offers: list[Offer]


class AcceptOfferResponse(BaseModel):
    offer_id: uuid.UUID
    order_id: uuid.UUID
    status: Literal["ACCEPTED"] = "ACCEPTED"
    assignment_id: uuid.UUID


class RiderSettings(BaseModel):
    accepting_orders: bool


def _own_profile(
    rider_id: uuid.UUID, principal: Annotated[Principal, Depends(require("RIDER"))]
) -> Principal:
    if principal.rider_id != rider_id:
        raise ForbiddenError("You may only act as yourself")
    return principal


OwnProfile = Annotated[Principal, Depends(_own_profile)]


@router.get("/{rider_id}/offers", summary="List open offers", responses=errors(401, 403))
def list_offers(rider_id: uuid.UUID, _: OwnProfile) -> RiderOffersResponse:
    """Offers this rider can still accept. Each one is open for 30 seconds."""
    return RiderOffersResponse(
        offers=[
            Offer(offer_id=offer_id, order_id=order_id)
            for offer_id, order_id in offers.open_offers(rider_id)
        ]
    )


@router.get(
    "/{rider_id}/dashboard", summary="Offers and current orders", responses=errors(401, 403)
)
def get_dashboard(rider_id: uuid.UUID, _: OwnProfile) -> dashboard.RiderDashboard:
    """What the rider app shows. An offer has only what is needed to decide on it."""
    return dashboard.load(rider_id)


@router.patch("/{rider_id}", summary="Start or stop receiving offers", responses=errors(401, 403))
def change_settings(rider_id: uuid.UUID, body: RiderSettings, rider: OwnProfile) -> RiderSettings:
    dashboard.set_accepting(rider, body.accepting_orders)
    return body


@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    summary="Accept an offer",
    responses=errors(401, 403, 404, 409),
)
def accept_offer(
    rider_id: uuid.UUID, offer_id: uuid.UUID, rider: OwnProfile
) -> AcceptOfferResponse:
    """Assigns the order to the rider. No request body is needed.

    Refused with `409` if the offer has expired (`OFFER_EXPIRED`), was already closed
    (`OFFER_NOT_AVAILABLE`), or the rider is full (`RIDER_CAPACITY_REACHED`).
    """
    accepted = offers.accept_offer(rider_id, offer_id, rider.user_id)
    return AcceptOfferResponse(
        offer_id=accepted.offer_id,
        order_id=accepted.order_id,
        assignment_id=accepted.assignment_id,
    )

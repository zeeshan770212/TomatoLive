from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.api.types import errors, text
from app.config import get_settings
from app.infrastructure.limits import allow
from app.modules.auth.dependencies import Visitor
from app.modules.places import search


def limited(request: Request, visitor: Visitor) -> None:
    """The search server is shared with others, so one visitor must not use it up."""
    address = request.client.host if request.client else "unknown"
    who = visitor.user_id if visitor else address
    allow("places", who, get_settings().rate_limit_places_per_minute)


router = APIRouter(prefix="/api/places", tags=["places"], dependencies=[Depends(limited)])


class PlaceResponse(BaseModel):
    name: str
    address: str
    lat: float
    lng: float


class PlacesResponse(BaseModel):
    places: list[PlaceResponse]


# Not the strict types of request bodies: in an address every number is text.
Lat = Annotated[float, Query(ge=-85, le=85, allow_inf_nan=False)]
Lng = Annotated[float, Query(ge=-180, le=180, allow_inf_nan=False)]


@router.get("", summary="Search for an address", responses=errors(429, 503))
def search_places(
    q: Annotated[text(200, 3), Query()],  # type: ignore[valid-type]
    lat: Lat,
    lng: Lng,
) -> PlacesResponse:
    """Up to six places in India, those near the given point first. No sign-in needed."""
    return PlacesResponse(
        places=[PlaceResponse(**vars(place)) for place in search.find(q, lat, lng)]
    )


@router.get("/at", summary="The address at a point", responses=errors(429, 503))
def place_at(lat: Lat, lng: Lng) -> PlacesResponse:
    """The street and area, or an empty list if none is known there. No sign-in needed."""
    place = search.at(lat, lng)
    return PlacesResponse(places=[PlaceResponse(**vars(place))] if place else [])

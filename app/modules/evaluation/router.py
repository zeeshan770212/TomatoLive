"""Test hook that creates actors in bulk. Mounted only when ENABLE_EVAL_ENDPOINTS=true."""

import math
import random
import uuid
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import insert

from app.api.types import GeoLatitude, Longitude
from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import MenuItem, Restaurant, Rider, User
from app.modules.auth.security import create_token
from app.modules.locations.store import Position, mark_online

router = APIRouter(prefix="/api/eval", tags=["evaluation"])

SPREAD_METERS = 1500
METERS_PER_DEGREE = 111_320
# The cheapest item is the default for orders that name no item.
MENU = (("Veg Thali", 25000), ("Paneer Biryani", 32000), ("Family Combo", 75000))

Count = Annotated[int, Field(ge=0, strict=True)]


class Near(BaseModel):
    lat: GeoLatitude
    lng: Longitude


class EvalActorsRequest(BaseModel):
    riders: Count
    restaurants: Count
    customers: Count
    near: Near = Near(lat=17.385, lng=78.4867)
    rider_capacity: Annotated[int, Field(ge=1, le=100, strict=True)] = 2

    @field_validator("riders", "restaurants", "customers")
    @classmethod
    def _within_limit(cls, value: int, info: Any) -> int:
        limit = getattr(get_settings(), f"eval_max_{info.field_name}")
        if value > limit:
            raise ValueError(f"must be at most {limit}")
        return value


class Actor(BaseModel):
    id: uuid.UUID
    token: str


class RiderActor(Actor):
    capacity: int


class EvalActorsResponse(BaseModel):
    riders: list[RiderActor]
    restaurants: list[Actor]
    customers: list[Actor]


@router.post("/actors", summary="Create test riders, restaurants, and customers")
def create_actors(body: EvalActorsRequest) -> EvalActorsResponse:
    """Riders and restaurants are placed within 1.5 km of `near`. Riders start online, and
    go offline after 60 seconds without a ping. Restaurants get a default menu."""
    customers = [_user("CUSTOMER") for _ in range(body.customers)]
    owners = [_user("RESTAURANT") for _ in range(body.restaurants)]
    rider_users = [_user("RIDER") for _ in range(body.riders)]
    restaurants = [
        {
            "id": uuid.uuid4(),
            "user_id": owner["id"],
            "name": f"Test Restaurant {number}",
            "address_text": "Evaluation address",
            "approval_status": "APPROVED",
            "is_active": True,
            **dict(zip(("latitude", "longitude"), _nearby(body.near), strict=True)),
        }
        for number, owner in enumerate(owners, start=1)
    ]
    riders = [
        {
            "id": uuid.uuid4(),
            "user_id": user["id"],
            "capacity": body.rider_capacity,
            "approval_status": "APPROVED",
            "is_enabled": True,
        }
        for user in rider_users
    ]
    menu = [
        {"restaurant_id": restaurant["id"], "name": name, "price_minor": price}
        for restaurant in restaurants
        for name, price in MENU
    ]
    with transaction() as session:
        for model, rows in (
            (User, customers + owners + rider_users),
            (Restaurant, restaurants),
            (Rider, riders),
            (MenuItem, menu),
        ):
            if rows:
                session.execute(insert(model), rows)
        # Before the commit, so a Redis failure leaves no riders that dispatch cannot see.
        if riders:
            mark_online(Position(rider["id"], *_nearby(body.near)) for rider in riders)

    return EvalActorsResponse(
        riders=[
            RiderActor(id=r["id"], token=_token(r["user_id"], "RIDER"), capacity=r["capacity"])
            for r in riders
        ],
        restaurants=[
            Actor(id=r["id"], token=_token(r["user_id"], "RESTAURANT")) for r in restaurants
        ],
        customers=[Actor(id=c["id"], token=_token(c["id"], "CUSTOMER")) for c in customers],
    )


def _user(role: str) -> dict[str, Any]:
    # No password hash: these accounts can only use the token returned here.
    user_id = uuid.uuid4()
    return {"id": user_id, "email": f"{user_id}@eval.invalid", "role": role}


def _token(user_id: uuid.UUID, role: str) -> str:
    return create_token(user_id, role, timedelta(minutes=get_settings().eval_token_expire_minutes))


def _nearby(near: Near) -> tuple[float, float]:
    """A random point, evenly spread over a disc around `near`."""
    distance = SPREAD_METERS * math.sqrt(random.random())
    bearing = random.uniform(0, 2 * math.pi)
    lat = near.lat + distance * math.cos(bearing) / METERS_PER_DEGREE
    scale = METERS_PER_DEGREE * math.cos(math.radians(near.lat))
    lng = near.lng + distance * math.sin(bearing) / scale
    return min(max(lat, -85.0), 85.0), (lng + 180) % 360 - 180

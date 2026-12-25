"""One-click demo sign-in. Mounted only when ENABLE_DEMO=true, because it hands out accounts."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.types import errors
from app.errors import NotFoundError
from app.infrastructure.database import transaction
from app.models import MenuItem, Restaurant, Rider, User
from app.modules.auth import sessions
from app.modules.auth.router import Device, Finish, count_address
from app.modules.auth.schemas import TokenResponse
from app.modules.demo.data import CENTRE, RESTAURANTS

router = APIRouter(prefix="/api/demo", tags=["demo"])

DOMAIN = "demo.invalid"
_SEED_LOCK = 7_402_118


class DemoRestaurant(BaseModel):
    id: uuid.UUID
    name: str


class Demo(BaseModel):
    centre: dict[str, float]
    restaurants: list[DemoRestaurant]


class DemoSession(BaseModel):
    role: Literal["CUSTOMER", "RESTAURANT", "RIDER", "ADMIN"]
    restaurant_id: Annotated[
        uuid.UUID | None, Field(description="Which demo restaurant to run; the first if left out")
    ] = None


@router.get("", summary="Demo restaurants")
def demo() -> Demo:
    seed()
    with transaction() as session:
        rows = session.execute(
            select(Restaurant.id, Restaurant.name)
            .join(User, User.id == Restaurant.user_id)
            .where(User.email.like(f"%@{DOMAIN}"))
            .order_by(User.email)
        ).all()
    return Demo(
        centre={"lat": CENTRE[0], "lng": CENTRE[1]},
        restaurants=[DemoRestaurant(id=row[0], name=row[1]) for row in rows],
    )


@router.post(
    "/session",
    summary="Sign in to a demo account",
    dependencies=[Depends(count_address)],
    responses=errors(404, 429),
)
def demo_session(body: DemoSession, finish: Finish, device: Device) -> TokenResponse:
    """Customers and riders are new each time. Restaurants and the admin are shared."""
    seed()
    with transaction() as session:
        if body.role in ("CUSTOMER", "RIDER"):
            user = User(
                email=f"{body.role.lower()}-{uuid.uuid4()}@{DOMAIN}",
                role=body.role,
                full_name="Asha Rao" if body.role == "CUSTOMER" else "Imran Khan",
            )
            session.add(user)
            session.flush()
            if body.role == "RIDER":
                session.add(
                    Rider(
                        user_id=user.id,
                        capacity=2,
                        vehicle_type="SCOOTER",
                        approval_status="APPROVED",
                        is_enabled=True,
                    )
                )
        else:
            query = select(User).where(User.email.like(f"%@{DOMAIN}"), User.role == body.role)
            if body.role == "RESTAURANT":
                query = query.join(Restaurant, Restaurant.user_id == User.id)
                if body.restaurant_id:
                    query = query.where(Restaurant.id == body.restaurant_id)
            found = session.scalars(query.order_by(User.email).limit(1)).one_or_none()
            if found is None:
                raise NotFoundError("Demo restaurant not found")
            user = found
            if user.role == "ADMIN":
                # Anyone can open this account, so it must not control who else is staff.
                user.staff_role = "OPERATIONS"
        result = sessions.start(session, user, device)
    return finish(result)


def seed() -> None:
    """Create the demo restaurants and admin once, however many requests ask at a time."""
    admin = f"admin@{DOMAIN}"
    with transaction() as session:
        if session.scalar(select(User.id).where(User.email == admin)):
            return
        session.execute(select(func.pg_advisory_xact_lock(_SEED_LOCK)))
        if session.scalar(select(User.id).where(User.email == admin)):
            return
        # No password hash, so these accounts can only be reached through this module.
        session.add(
            User(email=admin, role="ADMIN", staff_role="OPERATIONS", full_name="Demo staff")
        )
        for number, (name, address, lat, lng, menu) in enumerate(RESTAURANTS, start=1):
            owner = User(email=f"restaurant-{number:02}@{DOMAIN}", role="RESTAURANT")
            session.add(owner)
            session.flush()
            restaurant = Restaurant(
                user_id=owner.id,
                name=name,
                address_text=address,
                latitude=lat,
                longitude=lng,
                approval_status="APPROVED",
                is_active=True,
            )
            session.add(restaurant)
            session.flush()
            session.add_all(
                MenuItem(
                    restaurant_id=restaurant.id,
                    name=item,
                    description=description,
                    price_minor=price * 100,
                )
                for item, description, price in menu
            )

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.types import Money, errors, text, to_major
from app.errors import ForbiddenError, NotFoundError
from app.infrastructure.database import transaction
from app.models import MenuItem, Restaurant, User
from app.modules.auth.dependencies import CurrentUser, Principal, require

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])

# Accounts made by /api/eval/actors. They are left out of the list customers browse.
EVAL_EMAILS = "%@eval.invalid"


class RestaurantResponse(BaseModel):
    id: uuid.UUID
    name: str
    address: str
    lat: float
    lng: float
    item_count: int
    price_from: Money


class RestaurantsResponse(BaseModel):
    restaurants: list[RestaurantResponse]


class MenuItemResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    price: Money
    currency: str
    is_available: bool


class MenuResponse(BaseModel):
    restaurant_id: uuid.UUID
    items: list[MenuItemResponse]


# Whole paise only, and small enough that an order of many items still fits its column.
Price = Annotated[
    float, Field(ge=1, le=100_000, multiple_of=0.01, allow_inf_nan=False, examples=[250])
]


class NewMenuItem(BaseModel):
    name: text(200)  # type: ignore[valid-type]
    description: text(500) | None = None  # type: ignore[valid-type]
    price: Price


class MenuItemChange(BaseModel):
    """Fields left out keep their value. Orders already placed keep the price they were given."""

    name: text(200) | None = None  # type: ignore[valid-type]
    description: text(500, min_length=0) | None = None  # type: ignore[valid-type]
    price: Price | None = None
    is_available: bool | None = None


def _own_restaurant(
    restaurant_id: uuid.UUID, principal: Annotated[Principal, Depends(require("RESTAURANT"))]
) -> None:
    if principal.restaurant_id != restaurant_id:
        raise ForbiddenError("You may only change your own menu")


OwnRestaurant = Annotated[None, Depends(_own_restaurant)]


@router.get("", summary="List restaurants that can take orders", responses=errors(401))
def list_restaurants(_: CurrentUser) -> RestaurantsResponse:
    """Up to 200, by name. Restaurants with nothing available are left out, and so are the ones
    created by the evaluation hook."""
    with transaction() as session:
        rows = session.execute(
            select(Restaurant, func.count(MenuItem.id), func.min(MenuItem.price_minor))
            .join(MenuItem, MenuItem.restaurant_id == Restaurant.id)
            .join(User, User.id == Restaurant.user_id)
            .where(
                Restaurant.is_active,
                User.is_active,
                MenuItem.is_available,
                User.email.not_like(EVAL_EMAILS),
            )
            .group_by(Restaurant.id)
            .order_by(Restaurant.name)
            .limit(200)
        ).all()
    return RestaurantsResponse(
        restaurants=[
            RestaurantResponse(
                id=r.id,
                name=r.name,
                address=r.address_text,
                lat=r.latitude,
                lng=r.longitude,
                item_count=count,
                price_from=to_major(cheapest),
            )
            for r, count, cheapest in rows
        ]
    )


@router.get("/{restaurant_id}/menu", summary="List orderable items", responses=errors(401, 404))
def get_menu(restaurant_id: uuid.UUID, user: CurrentUser) -> MenuResponse:
    """The restaurant itself also sees its unavailable items."""
    query = select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
    if user.restaurant_id != restaurant_id:
        query = query.where(MenuItem.is_available)
    with transaction() as session:
        restaurant = session.get(Restaurant, restaurant_id)
        if restaurant is None or not (restaurant.is_active or user.restaurant_id == restaurant_id):
            raise NotFoundError("Restaurant not found")
        items = session.scalars(query.order_by(MenuItem.price_minor, MenuItem.id)).all()
    return MenuResponse(restaurant_id=restaurant_id, items=[_item(i) for i in items])


@router.post(
    "/{restaurant_id}/menu",
    status_code=201,
    summary="Add a menu item",
    responses=errors(401, 403),
)
def add_item(restaurant_id: uuid.UUID, body: NewMenuItem, _: OwnRestaurant) -> MenuItemResponse:
    with transaction() as session:
        item = MenuItem(
            restaurant_id=restaurant_id,
            name=body.name,
            description=body.description,
            price_minor=round(body.price * 100),
        )
        session.add(item)
        session.flush()
        session.refresh(item)
        return _item(item)


@router.patch(
    "/{restaurant_id}/menu/{item_id}",
    summary="Change a menu item",
    responses=errors(401, 403, 404),
)
def change_item(
    restaurant_id: uuid.UUID, item_id: uuid.UUID, body: MenuItemChange, _: OwnRestaurant
) -> MenuItemResponse:
    with transaction() as session:
        item = session.get(MenuItem, item_id)
        if item is None or item.restaurant_id != restaurant_id:
            raise NotFoundError("Menu item not found")
        if body.name is not None:
            item.name = body.name
        if body.description is not None:
            item.description = body.description or None
        if body.price is not None:
            item.price_minor = round(body.price * 100)
        if body.is_available is not None:
            item.is_available = body.is_available
        session.flush()
        session.refresh(item)
        return _item(item)


def _item(item: MenuItem) -> MenuItemResponse:
    return MenuItemResponse(
        id=item.id,
        name=item.name,
        description=item.description,
        price=to_major(item.price_minor),
        currency=item.currency,
        is_available=item.is_available,
    )

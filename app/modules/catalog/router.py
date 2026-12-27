"""Restaurants and their menus: public to read, each restaurant's own to change."""

import math
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import time
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import ColumnElement, Float, and_, cast, func, null, or_, select
from sqlalchemy.orm import Session

from app.api.types import GeoLatitude, Limit, Longitude, Money, Offset, errors, page, text, to_major
from app.config import get_settings
from app.errors import ForbiddenError, NotFoundError
from app.infrastructure.database import transaction
from app.infrastructure.limits import allow
from app.models import MenuItem, Restaurant, User
from app.modules.auth.dependencies import Principal, Visitor, require
from app.modules.catalog import options, photos
from app.modules.catalog.hours import is_open, open_now
from app.modules.catalog.photos import photo_url
from app.modules.pricing.bill import delivery_fee
from app.modules.tracking.eta import road_minutes

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])

# Accounts made by /api/eval/actors. They are left out of the list customers browse.
EVAL_EMAILS = "%@eval.invalid"
METRES_PER_DEGREE = 111_320

Cuisine = Literal[
    "Andhra",
    "Bakery",
    "Bengali",
    "Beverages",
    "Biryani",
    "Burgers",
    "Cafe",
    "Chaat",
    "Chinese",
    "Desserts",
    "Fast food",
    "Gujarati",
    "Healthy",
    "Hyderabadi",
    "Ice cream",
    "Italian",
    "Kebabs",
    "Kerala",
    "Mughlai",
    "North Indian",
    "Pizza",
    "Rajasthani",
    "Rolls",
    "Seafood",
    "South Indian",
    "Sweets",
    "Thali",
]
FoodType = Literal["VEG", "EGG", "NON_VEG"]


class RestaurantResponse(BaseModel):
    id: uuid.UUID
    name: str
    address: str
    lat: float
    lng: float
    description: str | None
    cuisines: list[str]
    photo_url: str | None
    is_open: bool = Field(description="Taking orders at this moment")
    is_accepting_orders: bool = Field(description="False while the restaurant has paused orders")
    opens_at: time | None = Field(description="City time; null when open around the clock")
    closes_at: time | None
    pure_veg: bool = Field(description="Every dish on sale is marked vegetarian")
    item_count: int
    price_from: Money | None
    distance_m: int | None = Field(description="From the `lat` and `lng` asked about")
    delivery_fee: Money | None = Field(description="To the `lat` and `lng` asked about, before tax")
    preparation_minutes: int = Field(description="What this restaurant usually needs")
    delivery_minutes: int | None = Field(
        description="Usual time from ordering to the `lat` and `lng` asked about"
    )
    matching_dishes: list[str] = Field(description="Up to 3 dishes that match the search")


class RestaurantsResponse(BaseModel):
    restaurants: list[RestaurantResponse]
    has_more: bool
    cuisines: list[str] = Field(description="What the search found, before the other filters")


class MenuItemResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    category: str | None
    food_type: FoodType | None
    photo_url: str | None
    price: Money
    currency: str
    is_available: bool
    option_groups: list[options.OptionGroupResponse] = Field(description="Sizes and add-ons")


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
    category: text(60) | None = None  # type: ignore[valid-type]
    food_type: FoodType | None = None
    price: Price


class MenuItemChange(BaseModel):
    """Fields left out keep their value. Orders already placed keep the price they were given."""

    name: text(200) | None = None  # type: ignore[valid-type]
    description: text(500, min_length=0) | None = None  # type: ignore[valid-type]
    category: text(60, min_length=0) | None = None  # type: ignore[valid-type]
    food_type: FoodType | None = None
    price: Price | None = None
    is_available: bool | None = None


class RestaurantChange(BaseModel):
    """Fields left out keep their value. Name, address, and licence were reviewed by staff, so
    they cannot be changed here."""

    description: text(500, min_length=0) | None = None  # type: ignore[valid-type]
    cuisines: Annotated[list[Cuisine], Field(max_length=5)] | None = None
    opens_at: time | None = Field(None, description="Send both times, or null for both")
    closes_at: time | None = None
    is_accepting_orders: bool | None = None
    preparation_minutes: Annotated[int, Field(ge=1, le=180, strict=True)] | None = None

    @model_validator(mode="after")
    def _both_times(self) -> Self:
        sent = {"opens_at", "closes_at"} & self.model_fields_set
        if len(sent) == 1 or (self.opens_at is None) != (self.closes_at is None):
            raise ValueError("send opens_at and closes_at together")
        if self.opens_at is not None:
            if self.opens_at == self.closes_at:
                raise ValueError("opens_at and closes_at must differ")
            if self.opens_at.tzinfo or (self.closes_at and self.closes_at.tzinfo):
                raise ValueError("times are city time, without a zone")
        return self


def _own_restaurant(
    restaurant_id: uuid.UUID, principal: Annotated[Principal, Depends(require("RESTAURANT"))]
) -> None:
    if principal.restaurant_id != restaurant_id:
        raise ForbiddenError("You may only change your own restaurant")


OwnRestaurant = Annotated[None, Depends(_own_restaurant)]
Photo = Annotated[bytes, Depends(photos.photo_body)]
_PHOTO_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            kind: {"schema": {"type": "string", "format": "binary"}}
            for kind in ("image/jpeg", "image/png", "image/webp")
        },
    }
}


def _metres_from(lat: float, lng: float) -> ColumnElement[float]:
    """Great-circle distance by the haversine formula."""
    a = func.power(func.sin(func.radians(Restaurant.latitude - lat) / 2), 2) + (
        func.cos(func.radians(lat))
        * func.cos(func.radians(Restaurant.latitude))
        * func.power(func.sin(func.radians(Restaurant.longitude - lng) / 2), 2)
    )
    metres: ColumnElement[float] = 2 * 6_371_000 * func.asin(func.least(1, func.sqrt(a)))
    return metres


@router.get("", summary="Restaurants with something on sale", responses=errors(401, 429))
def list_restaurants(
    _: Visitor,
    lat: Annotated[GeoLatitude | None, Query(strict=False)] = None,
    lng: Annotated[Longitude | None, Query(strict=False)] = None,
    q: Annotated[str, Query(max_length=100, description="Restaurant, cuisine, or dish")] = "",
    cuisine: Cuisine | None = None,
    open_only: Annotated[bool, Query(description="Taking orders at this moment")] = False,
    pure_veg: bool = False,
    sort: Literal["nearest", "price", "name"] = "nearest",
    limit: Limit = 50,
    offset: Offset = 0,
) -> RestaurantsResponse:
    """With `lat` and `lng`, only those that deliver there. Restaurants that are open come before
    those that are closed. Without a position, `nearest` sorts by name."""
    here = _metres_from(lat, lng) if lat is not None and lng is not None else cast(null(), Float)
    on_sale = and_(MenuItem.restaurant_id == Restaurant.id, MenuItem.is_available)
    query = (
        select(Restaurant, here)
        .join(User, User.id == Restaurant.user_id)
        .where(Restaurant.is_active, User.is_active, User.email.not_like(EVAL_EMAILS))
        .where(select(MenuItem.id).where(on_sale).exists())
    )
    wanted = q.replace("\x00", "").strip()
    dish = and_(MenuItem.is_available, MenuItem.name.icontains(wanted, autoescape=True))
    if wanted:
        query = query.where(
            or_(
                Restaurant.name.icontains(wanted, autoescape=True),
                func.array_to_string(Restaurant.cuisines, ",").icontains(wanted, autoescape=True),
                select(MenuItem.id).where(MenuItem.restaurant_id == Restaurant.id, dish).exists(),
            )
        )
    if lat is not None and lng is not None:
        furthest = get_settings().delivery_max_distance_m
        reach = furthest / METRES_PER_DEGREE
        query = query.where(Restaurant.latitude.between(lat - reach, lat + reach), here <= furthest)
    unfiltered = query
    if cuisine:
        query = query.where(Restaurant.cuisines.contains([cuisine]))
    if open_only:
        query = query.where(open_now())
    if pure_veg:
        other = MenuItem.food_type.is_distinct_from("VEG")
        query = query.where(~select(MenuItem.id).where(on_sale, other).exists())
    cheapest = select(func.min(MenuItem.price_minor)).where(on_sale).scalar_subquery()
    first: dict[str, ColumnElement[Any]] = {
        "nearest": here,
        "price": cheapest,
        "name": func.lower(Restaurant.name),
    }
    query = query.order_by(open_now().desc(), first[sort], Restaurant.name, Restaurant.id)
    with transaction() as session:
        cuisines = session.scalars(
            unfiltered.with_only_columns(func.unnest(Restaurant.cuisines)).distinct()
        ).all()
        fetched = session.execute(query.limit(limit + 1).offset(offset)).all()
        found_rows, has_more = page(fetched, limit)
        rows = [row[0] for row in found_rows]
        distances = {row[0].id: row[1] for row in found_rows if row[1] is not None}
        found = _views(session, rows, distances, dish if wanted else None)
    return RestaurantsResponse(restaurants=found, has_more=has_more, cuisines=sorted(cuisines))


def _views(
    session: Session,
    rows: Sequence[Restaurant],
    distances: dict[uuid.UUID, float],
    dish: ColumnElement[bool] | None = None,
) -> list[RestaurantResponse]:
    ids = [r.id for r in rows]
    menus = {
        key: (count, cheapest, veg)
        for key, count, cheapest, veg in session.execute(
            select(
                MenuItem.restaurant_id,
                func.count(MenuItem.id),
                func.min(MenuItem.price_minor),
                func.bool_and(func.coalesce(MenuItem.food_type == "VEG", False)),
            )
            .where(MenuItem.restaurant_id.in_(ids), MenuItem.is_available)
            .group_by(MenuItem.restaurant_id)
        )
    }
    matches: dict[uuid.UUID, list[str]] = defaultdict(list)
    if dish is not None:
        for key, name in session.execute(
            select(MenuItem.restaurant_id, MenuItem.name)
            .where(MenuItem.restaurant_id.in_(ids), dish)
            .order_by(MenuItem.name)
        ):
            if len(matches[key]) < 3:
                matches[key].append(name)
    views = []
    for r in rows:
        count, cheapest, veg = menus.get(r.id, (0, None, False))
        metres = distances.get(r.id)
        views.append(
            RestaurantResponse(
                id=r.id,
                name=r.name,
                address=r.address_text,
                lat=r.latitude,
                lng=r.longitude,
                description=r.description,
                cuisines=r.cuisines,
                photo_url=photo_url(r.photo_id),
                is_open=is_open(r),
                is_accepting_orders=r.is_accepting_orders,
                opens_at=r.opens_at,
                closes_at=r.closes_at,
                pure_veg=veg,
                item_count=count,
                price_from=None if cheapest is None else to_major(cheapest),
                distance_m=None if metres is None else round(metres),
                delivery_fee=None
                if metres is None
                else to_major(delivery_fee(metres, get_settings())),
                preparation_minutes=r.preparation_minutes,
                delivery_minutes=None
                if metres is None
                else math.ceil(
                    r.preparation_minutes
                    + get_settings().eta_pickup_handling_minutes
                    + road_minutes(metres / 1000)
                ),
                matching_dishes=matches.get(r.id, []),
            )
        )
    return views


def _visible(session: Session, restaurant_id: uuid.UUID, user: Principal | None) -> Restaurant:
    """Its own restaurant can look before it is approved; nobody else can."""
    restaurant = session.get(Restaurant, restaurant_id)
    own = user is not None and user.restaurant_id == restaurant_id
    if restaurant is None or not (restaurant.is_active or own):
        raise NotFoundError("Restaurant not found")
    return restaurant


@router.get("/{restaurant_id}", summary="One restaurant", responses=errors(401, 404, 429))
def get_restaurant(restaurant_id: uuid.UUID, user: Visitor) -> RestaurantResponse:
    with transaction() as session:
        return _views(session, [_visible(session, restaurant_id, user)], {})[0]


@router.patch("/{restaurant_id}", summary="Change my restaurant's page", responses=errors(401, 403))
def change_restaurant(
    restaurant_id: uuid.UUID, body: RestaurantChange, _: OwnRestaurant
) -> RestaurantResponse:
    with transaction() as session:
        row = session.get_one(Restaurant, restaurant_id)
        if body.description is not None:
            row.description = body.description or None
        if body.cuisines is not None:
            row.cuisines = list(dict.fromkeys(body.cuisines))
        if "opens_at" in body.model_fields_set:
            row.opens_at, row.closes_at = body.opens_at, body.closes_at
        if body.is_accepting_orders is not None:
            row.is_accepting_orders = body.is_accepting_orders
        if body.preparation_minutes is not None:
            row.preparation_minutes = body.preparation_minutes
        session.flush()
        return _views(session, [row], {})[0]


@router.put(
    "/{restaurant_id}/photo",
    summary="Set my restaurant's photo",
    responses=errors(401, 403, 413),
    openapi_extra=_PHOTO_BODY,
)
def set_photo(restaurant_id: uuid.UUID, _: OwnRestaurant, body: Photo) -> RestaurantResponse:
    """The body is the picture itself: JPEG, PNG, or WebP, up to 8 MB."""
    allow("photo", restaurant_id, 30)
    content = photos.clean(body)
    with transaction() as session:
        row = session.get_one(Restaurant, restaurant_id, with_for_update=True)
        photos.replace(session, row, content)
        return _views(session, [row], {})[0]


@router.get(
    "/{restaurant_id}/menu", summary="List orderable items", responses=errors(401, 404, 429)
)
def get_menu(restaurant_id: uuid.UUID, user: Visitor) -> MenuResponse:
    """The restaurant itself also sees its unavailable items."""
    query = select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
    if user is None or user.restaurant_id != restaurant_id:
        query = query.where(MenuItem.is_available)
    with transaction() as session:
        _visible(session, restaurant_id, user)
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
            category=body.category,
            food_type=body.food_type,
            price_minor=round(body.price * 100),
        )
        session.add(item)
        session.flush()
        session.refresh(item)
        return _item(item)


@router.patch(
    "/{restaurant_id}/menu/{item_id}",
    summary="Change a menu item",
    description="A price is ignored while the dish has sizes, because those set it.",
    responses=errors(401, 403, 404),
)
def change_item(
    restaurant_id: uuid.UUID, item_id: uuid.UUID, body: MenuItemChange, _: OwnRestaurant
) -> MenuItemResponse:
    with transaction() as session:
        item = _own_item(session, restaurant_id, item_id)
        if body.name is not None:
            item.name = body.name
        if body.description is not None:
            item.description = body.description or None
        if body.category is not None:
            item.category = body.category or None
        if body.food_type is not None:
            item.food_type = body.food_type
        if body.price is not None and options.lowest_size(item.option_groups) is None:
            item.price_minor = round(body.price * 100)
        if body.is_available is not None:
            item.is_available = body.is_available
        session.flush()
        session.refresh(item)
        return _item(item)


@router.put(
    "/{restaurant_id}/menu/{item_id}/photo",
    summary="Set a menu item's photo",
    responses=errors(401, 403, 404, 413),
    openapi_extra=_PHOTO_BODY,
)
def set_item_photo(
    restaurant_id: uuid.UUID, item_id: uuid.UUID, _: OwnRestaurant, body: Photo
) -> MenuItemResponse:
    """The body is the picture itself: JPEG, PNG, or WebP, up to 8 MB."""
    allow("photo", restaurant_id, 30)
    content = photos.clean(body)
    with transaction() as session:
        item = _own_item(session, restaurant_id, item_id)
        photos.replace(session, item, content)
        return _item(item)


@router.put(
    "/{restaurant_id}/menu/{item_id}/options",
    summary="Set a menu item's sizes and add-ons",
    responses=errors(401, 403, 404),
)
def set_options(
    restaurant_id: uuid.UUID, item_id: uuid.UUID, body: options.OptionGroups, _: OwnRestaurant
) -> MenuItemResponse:
    """Replaces the whole list. Orders already placed keep what they were given.

    With a group that sets the price, the dish's own price becomes its cheapest size on sale."""
    with transaction() as session:
        item = _own_item(session, restaurant_id, item_id)
        item.option_groups = options.to_store(body, item.option_groups)
        lowest = options.lowest_size(item.option_groups)
        if lowest is not None:
            item.price_minor = lowest
        session.flush()
        return _item(item)


@router.delete(
    "/{restaurant_id}/menu/{item_id}",
    status_code=204,
    summary="Remove a menu item",
    responses=errors(401, 403, 404),
)
def remove_item(restaurant_id: uuid.UUID, item_id: uuid.UUID, _: OwnRestaurant) -> None:
    """Orders already placed keep its name and price."""
    with transaction() as session:
        item = _own_item(session, restaurant_id, item_id)
        photos.replace(session, item, None)
        session.delete(item)


def _own_item(session: Session, restaurant_id: uuid.UUID, item_id: uuid.UUID) -> MenuItem:
    item = session.get(MenuItem, item_id, with_for_update=True)
    if item is None or item.restaurant_id != restaurant_id:
        raise NotFoundError("Menu item not found")
    return item


def _item(item: MenuItem) -> MenuItemResponse:
    return MenuItemResponse.model_validate(
        {
            "id": item.id,
            "name": item.name,
            "description": item.description,
            "category": item.category,
            "food_type": item.food_type,
            "photo_url": photo_url(item.photo_id),
            "price": to_major(item.price_minor),
            "currency": item.currency,
            "is_available": item.is_available,
            "option_groups": options.shown(item),
        }
    )

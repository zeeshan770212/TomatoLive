import uuid

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.api.types import Money, errors, to_major
from app.errors import NotFoundError
from app.infrastructure.database import transaction
from app.models import MenuItem, Restaurant
from app.modules.auth.dependencies import CurrentUser

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])


class MenuItemResponse(BaseModel):
    id: uuid.UUID
    name: str
    price: Money
    currency: str


class MenuResponse(BaseModel):
    restaurant_id: uuid.UUID
    items: list[MenuItemResponse]


@router.get("/{restaurant_id}/menu", summary="List orderable items", responses=errors(401, 404))
def get_menu(restaurant_id: uuid.UUID, _: CurrentUser) -> MenuResponse:
    with transaction() as session:
        restaurant = session.get(Restaurant, restaurant_id)
        if restaurant is None or not restaurant.is_active:
            raise NotFoundError("Restaurant not found")
        items = session.scalars(
            select(MenuItem)
            .where(MenuItem.restaurant_id == restaurant_id, MenuItem.is_available)
            .order_by(MenuItem.price_minor, MenuItem.id)
        ).all()
    return MenuResponse(
        restaurant_id=restaurant_id,
        items=[
            MenuItemResponse(
                id=i.id, name=i.name, price=to_major(i.price_minor), currency=i.currency
            )
            for i in items
        ],
    )

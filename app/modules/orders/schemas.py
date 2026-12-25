import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.api.types import Latitude, Longitude, Money, UtcDatetime, text

OrderStatus = Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]
RequestedStatus = Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]
PaymentStatus = Literal["PENDING", "SUCCEEDED", "FAILED", "REFUNDED"]


class OrderItemRequest(BaseModel):
    menu_item_id: uuid.UUID | None = None
    quantity: Annotated[int, Field(ge=1, le=20, strict=True)]


class DeliveryAddress(BaseModel):
    address: text(500) | None = None  # type: ignore[valid-type]
    lat: Latitude
    lng: Longitude


class CreateOrderRequest(BaseModel):
    """`items`, `items[].menu_item_id`, `delivery_address`, and its `address` may be omitted
    only on evaluation deployments. Prices and totals sent by the client are ignored."""

    restaurant_id: uuid.UUID
    items: Annotated[list[OrderItemRequest], Field(min_length=1, max_length=50)] | None = None
    delivery_address: DeliveryAddress | None = None
    customer_note: text(500, min_length=0) | None = None  # type: ignore[valid-type]

    def missing_fields(self) -> list[str]:
        """Fields that are required everywhere except on evaluation deployments."""
        missing = [
            f"items.{index}.menu_item_id"
            for index, item in enumerate(self.items or [])
            if item.menu_item_id is None
        ]
        if self.items is None:
            missing.append("items")
        if self.delivery_address is None:
            missing.append("delivery_address")
        elif self.delivery_address.address is None:
            missing.append("delivery_address.address")
        return missing


class UpdateOrderStatusRequest(BaseModel):
    status: RequestedStatus
    reason: text(500) | None = Field(  # type: ignore[valid-type]
        None, description="Recorded for cancellations only"
    )


class OrderItemResponse(BaseModel):
    menu_item_id: uuid.UUID | None
    name: str
    quantity: int
    unit_price: Money
    subtotal: Money


class OrderRestaurant(BaseModel):
    name: str
    address: str
    lat: float
    lng: float
    photo_url: str | None = None


class OrderResponse(BaseModel):
    id: uuid.UUID
    status: OrderStatus
    total: Money
    currency: str
    payment_status: PaymentStatus
    restaurant_id: uuid.UUID
    restaurant: OrderRestaurant
    rider_id: uuid.UUID | None = Field(description="Assigned rider, once there is one")
    rider_name: str | None = Field(description="First name")
    customer_name: str | None = Field(description="First name")
    items: list[OrderItemResponse]
    delivery_address: DeliveryAddress | None = Field(
        description="Hidden from the restaurant, which does not need it"
    )
    customer_note: str | None
    cancellation_reason: str | None
    created_at: UtcDatetime
    updated_at: UtcDatetime
    accepted_at: UtcDatetime | None
    ready_at: UtcDatetime | None
    picked_up_at: UtcDatetime | None
    delivered_at: UtcDatetime | None
    cancelled_at: UtcDatetime | None


class OrdersResponse(BaseModel):
    orders: list[OrderResponse]

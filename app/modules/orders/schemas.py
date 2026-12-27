import uuid
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.api.types import Latitude, Longitude, Money, UtcDatetime, text

# As typed by a customer: capitals do not matter.
CouponCode = Annotated[
    str,
    Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$"),
    AfterValidator(str.upper),
]
HandoverCode = Annotated[str, Field(pattern=r"^[0-9]{4}$", examples=["4821"])]
OrderStatus = Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]
RequestedStatus = Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]
PaymentStatus = Literal["PENDING", "SUCCEEDED", "FAILED", "REFUNDED"]


class OrderItemRequest(BaseModel):
    menu_item_id: uuid.UUID | None = None
    quantity: Annotated[int, Field(ge=1, le=20, strict=True)]
    option_ids: Annotated[list[uuid.UUID], Field(max_length=60)] = Field(
        default_factory=list, description="Chosen sizes and add-ons, from the menu"
    )

    @model_validator(mode="before")
    @classmethod
    def _accept_qty(cls, data: Any) -> Any:
        if isinstance(data, dict) and "qty" in data and "quantity" not in data:
            return {**data, "quantity": data["qty"]}
        return data


class DeliveryAddress(BaseModel):
    address: text(500) | None = None  # type: ignore[valid-type]
    lat: Latitude
    lng: Longitude


class CreateOrderRequest(BaseModel):
    """`items`, `items[].menu_item_id`, `delivery_address`, and its `address` may be omitted
    only on evaluation deployments, where `delivery_address` may also be plain text. Prices and
    totals sent by the client are ignored."""

    restaurant_id: uuid.UUID
    items: Annotated[list[OrderItemRequest], Field(min_length=1, max_length=50)] | None = None
    delivery_address: DeliveryAddress | None = None
    customer_note: text(500, min_length=0) | None = None  # type: ignore[valid-type]
    coupon_code: CouponCode | None = None
    expected_total: float | None = Field(
        None, description="The total the customer was shown. If it has changed: `PRICE_CHANGED`"
    )
    # An address without a position, which `missing_fields` refuses except in evaluation.
    address_text: SkipJsonSchema[text(500) | None] = None  # type: ignore[valid-type]

    @model_validator(mode="before")
    @classmethod
    def _accept_address_without_position(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = {key: value for key, value in data.items() if key != "address_text"}
        address = data.get("delivery_address")
        if isinstance(address, dict) and not {"lat", "lng"} & address.keys():
            address = address.get("address")
        if isinstance(address, str):
            data |= {"delivery_address": None, "address_text": address}
        return data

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


class QuoteResponse(BaseModel):
    """What this basket would cost now."""

    subtotal: Money
    delivery_fee: Money
    discount: Money
    tax: Money
    total: Money
    currency: str
    coupon_code: str | None = Field(description="The coupon, if it applies")
    coupon_problem: str | None = Field(description="Why the coupon does not apply")


class UpdateOrderStatusRequest(BaseModel):
    status: RequestedStatus
    reason: text(500) | None = Field(  # type: ignore[valid-type]
        None, description="Recorded for cancellations only"
    )
    preparation_minutes: Annotated[int, Field(ge=1, le=180, strict=True)] | None = Field(
        None,
        description="With `ACCEPTED`: when the food will be ready. Default: the restaurant's own",
    )
    code: HandoverCode | None = Field(
        None, description="With `DELIVERED`: the customer's code, if the order uses codes"
    )


class HandoverRequest(BaseModel):
    code: HandoverCode = Field(description="As shown by the rider")


class ChosenOption(BaseModel):
    id: uuid.UUID
    name: str
    price: Money


class OrderItemResponse(BaseModel):
    menu_item_id: uuid.UUID | None
    name: str
    options: list[ChosenOption]
    quantity: int
    unit_price: Money = Field(description="Including the chosen options")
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
    subtotal: Money = Field(description="The food, before any discount")
    delivery_fee: Money
    discount: Money
    tax: Money
    coupon_code: str | None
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
    uses_codes: bool = Field(description="Whether handing over the food needs a code")
    pickup_code: str | None = Field(description="Only for the rider, until pickup")
    delivery_code: str | None = Field(
        description="Only for the customer, while the food is on its way"
    )
    cancellation_reason: str | None
    cancelled_by: Literal["CUSTOMER", "RESTAURANT", "ADMIN", "SYSTEM"] | None = Field(
        description="`SYSTEM` when a step took too long"
    )
    created_at: UtcDatetime
    updated_at: UtcDatetime
    accepted_at: UtcDatetime | None
    ready_by: UtcDatetime | None = Field(description="When the restaurant expects to be done")
    ready_at: UtcDatetime | None
    picked_up_at: UtcDatetime | None
    delivered_at: UtcDatetime | None
    cancelled_at: UtcDatetime | None


class OrdersResponse(BaseModel):
    orders: list[OrderResponse]
    has_more: bool = Field(description="Send the last order's ID as `after` for the next page")

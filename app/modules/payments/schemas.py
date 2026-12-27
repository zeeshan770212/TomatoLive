import json
import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal, NoReturn

from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, BeforeValidator, Field, ValidationError

from app.api.types import text


def _not_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("must be a number")
    return value


class PaymentEventData(BaseModel):
    order_id: uuid.UUID
    amount: Annotated[
        Decimal,
        BeforeValidator(_not_bool),
        Field(
            ge=0,
            max_digits=14,
            decimal_places=2,
            allow_inf_nan=False,
            description="Same unit as the order's `total`",
            examples=[500],
        ),
    ]


class PaymentWebhookRequest(BaseModel):
    id: text(160) = Field(examples=["evt_123"])  # type: ignore[valid-type]
    type: Literal["payment.succeeded"]
    data: PaymentEventData


class PaymentWebhookResponse(BaseModel):
    received: bool = True
    processed: bool = Field(description="This delivery changed the payment")
    duplicate: bool = Field(description="This event was already recorded")


class RazorpayCheckout(BaseModel):
    """What Razorpay's payment window is opened with."""

    key_id: str = Field(description="Public; it can only start payments")
    order_id: str = Field(description="Razorpay's ID, not this API's")
    amount: int = Field(description="In paise, as Razorpay expects it")
    currency: str
    seconds_left: int = Field(description="Until the unpaid order is cancelled")
    name: str | None
    email: str | None
    phone: str | None


class CheckoutResponse(BaseModel):
    paid: bool
    razorpay: RazorpayCheckout | None = Field(None, description="Set if the customer must pay")


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not valid JSON")


def parse_event(body: bytes) -> PaymentWebhookRequest:
    """Parse numbers as Decimal, so an amount never passes through binary floating point."""
    try:
        content: Any = json.loads(body, parse_float=Decimal, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        problem = {"loc": ("body",), "msg": "Body is not valid JSON", "type": "json_invalid"}
        raise RequestValidationError([problem]) from exc
    try:
        return PaymentWebhookRequest.model_validate(content)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc

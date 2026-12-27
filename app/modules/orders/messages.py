"""Messages between a customer and the rider bringing their order, and how to call each other.

Both ends open when a rider takes the order and close when it is over, so neither keeps a way
to reach the other afterwards.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.types import UtcDatetime, errors, text
from app.errors import ConflictError, ForbiddenError
from app.infrastructure.database import transaction
from app.infrastructure.limits import allow
from app.models import ACTIVE_ASSIGNMENT, Assignment, Order, OrderMessage, Rider, User
from app.modules.auth.dependencies import CurrentUser, Principal
from app.modules.orders.access import order_not_found

router = APIRouter(prefix="/api/orders", tags=["orders"])
SHOWN = 200
PER_MINUTE = 20


class Message(BaseModel):
    id: int
    sender: Literal["CUSTOMER", "RIDER"]
    text: str
    sent_at: UtcDatetime


class Contact(BaseModel):
    name: str | None = Field(description="First name")
    phone: str | None


class Conversation(BaseModel):
    open: bool = Field(description="False before a rider is assigned and once the order is over")
    contact: Contact | None = Field(description="The other person, while the order is under way")
    messages: list[Message]


class NewMessage(BaseModel):
    text: Annotated[text(500), Field(examples=["I'm at the gate"])]  # type: ignore[valid-type]


def _rider_of(session: Session, principal: Principal, order_id: uuid.UUID) -> Rider | None:
    """The rider now carrying the order. Raises unless the caller is a party to it."""
    order = session.get(Order, order_id)
    if order is None:
        raise order_not_found()
    rider = session.scalar(
        select(Rider)
        .join(Assignment, Assignment.rider_id == Rider.id)
        .where(Assignment.order_id == order_id, Assignment.status.in_(ACTIVE_ASSIGNMENT))
    )
    if principal.role == "CUSTOMER" and order.customer_id == principal.user_id:
        return rider
    if principal.role == "RIDER" and rider and rider.id == principal.rider_id:
        return rider
    raise ForbiddenError("Only the customer and their rider can use these messages")


@router.get(
    "/{order_id}/messages",
    summary="Read the messages with your rider or customer",
    responses=errors(401, 403, 404),
)
def read_messages(order_id: uuid.UUID, user: CurrentUser) -> Conversation:
    """Oldest first. The rider can read them only until the order is delivered."""
    with transaction() as session:
        rider = _rider_of(session, user, order_id)
        contact = None
        if rider:
            order = session.get_one(Order, order_id)
            other = session.get_one(
                User, rider.user_id if user.role == "CUSTOMER" else order.customer_id
            )
            name = (other.full_name or "").split()
            contact = Contact(name=name[0] if name else None, phone=other.phone)
        rows = session.scalars(
            select(OrderMessage)
            .where(OrderMessage.order_id == order_id)
            .order_by(OrderMessage.id.desc())
            .limit(SHOWN)
        ).all()
        return Conversation(
            open=rider is not None,
            contact=contact,
            messages=[_view(row) for row in reversed(rows)],
        )


@router.post(
    "/{order_id}/messages",
    status_code=201,
    summary="Write to your rider or customer",
    responses=errors(401, 403, 404, 409, 429),
)
def send_message(order_id: uuid.UUID, body: NewMessage, user: CurrentUser) -> Message:
    allow("message", user.user_id, PER_MINUTE)
    with transaction() as session:
        if _rider_of(session, user, order_id) is None:
            raise ConflictError(
                "You can write to your rider while they have your order", code="CHAT_CLOSED"
            )
        row = OrderMessage(
            order_id=order_id, sender_user_id=user.user_id, sender_role=user.role, body=body.text
        )
        session.add(row)
        session.flush()
        return _view(row)


def _view(row: OrderMessage) -> Message:
    return Message.model_validate(
        {"id": row.id, "sender": row.sender_role, "text": row.body, "sent_at": row.sent_at}
    )

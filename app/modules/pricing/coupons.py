"""Coupons: who may use one, and the pages where staff manage and customers find them."""

import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from fastapi import APIRouter
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.types import Limit, Money, Offset, UtcDatetime, errors, page, text, to_major
from app.errors import ConflictError, NotFoundError
from app.infrastructure.database import transaction
from app.infrastructure.limits import allow
from app.models import Coupon, Order, User
from app.modules.auth.dependencies import CurrentCustomer, Principal
from app.modules.pricing.bill import Offer
from app.modules.staff.router import Operations, Support, audit

router = APIRouter(tags=["coupons"])

WRONG_CODES_PER_MINUTE = 10
NewCode = Annotated[
    str, Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9]+$"), AfterValidator(str.upper)
]
Rupees = Annotated[float, Field(ge=0, le=100_000, multiple_of=0.01, allow_inf_nan=False)]


def not_usable(message: str) -> ConflictError:
    return ConflictError(message, code="COUPON_NOT_USABLE")


def redeem(
    session: Session, customer: Principal, code: str, subtotal: int, *, hold: bool
) -> Coupon:
    """The coupon, or a refusal the customer can read. With `hold`, the coupon stays locked until
    the order commits, so two orders cannot both take its last use."""
    if hold:
        # The customer first: a first-order coupon must not be used by two orders at once.
        # NO KEY UPDATE, because inserting any row that refers to this user takes a key share.
        session.execute(
            select(User.id).where(User.id == customer.user_id).with_for_update(key_share=True)
        )
    query = select(Coupon).where(Coupon.code == code)
    coupon = session.scalar(query.with_for_update(key_share=True) if hold else query)
    if coupon is None:
        allow("coupon", customer.user_id, WRONG_CODES_PER_MINUTE)
        raise not_usable("That coupon code doesn't exist")
    if problem := _problem(session, coupon, customer.user_id):
        raise not_usable(problem)
    if subtotal < coupon.min_subtotal_minor:
        short = to_major(coupon.min_subtotal_minor - subtotal)
        raise not_usable(f"Add ₹{short:g} more of food to use {coupon.code}")
    return coupon


def offer_of(coupon: Coupon) -> Offer:
    return Offer(coupon.kind, coupon.value, coupon.max_discount_minor)


def _problem(session: Session, coupon: Coupon, customer_id: uuid.UUID) -> str | None:
    """Everything but the size of the basket. A cancelled order gives its use back."""
    now: datetime = session.scalars(select(func.now())).one()
    if not coupon.is_active or (coupon.ends_at and coupon.ends_at <= now):
        return f"{coupon.code} has ended"
    if coupon.starts_at > now:
        return f"{coupon.code} hasn't started yet"
    counts = select(func.count(Order.id)).where(Order.status != "CANCELLED")
    used = counts.where(Order.coupon_id == coupon.id)
    if coupon.max_uses is not None and (session.scalar(used) or 0) >= coupon.max_uses:
        return f"{coupon.code} has been fully used"
    mine = Order.customer_id == customer_id
    if (
        coupon.max_uses_per_customer is not None
        and (session.scalar(used.where(mine)) or 0) >= coupon.max_uses_per_customer
    ):
        return f"You've already used {coupon.code}"
    if coupon.first_order_only and session.scalar(counts.where(mine)):
        return f"{coupon.code} is only for your first order"
    return None


# --- For customers


class CouponOffer(BaseModel):
    code: str
    title: str = Field(examples=["20% off, up to ₹100"])
    condition: str | None = Field(examples=["On food worth ₹199 or more"])


class CouponOffers(BaseModel):
    coupons: list[CouponOffer]


def _title(coupon: Coupon) -> str:
    if coupon.kind == "FREE_DELIVERY":
        return "Free delivery"
    if coupon.kind == "FLAT":
        return f"₹{to_major(coupon.value):g} off"
    most = coupon.max_discount_minor
    return f"{coupon.value}% off" + (f", up to ₹{to_major(most):g}" if most else "")


def _condition(coupon: Coupon) -> str | None:
    parts = []
    if coupon.min_subtotal_minor:
        parts.append(f"on food worth ₹{to_major(coupon.min_subtotal_minor):g} or more")
    if coupon.first_order_only:
        parts.append("on your first order")
    joined = ", ".join(parts)
    return joined[:1].upper() + joined[1:] or None


@router.get("/api/coupons", summary="Coupons I can use", responses=errors(401, 403))
def my_coupons(customer: CurrentCustomer) -> CouponOffers:
    """Listed coupons only. Private ones work by typing their code."""
    with transaction() as session:
        rows = session.scalars(
            select(Coupon)
            .where(
                Coupon.is_active,
                Coupon.is_listed,
                Coupon.starts_at <= func.now(),
                or_(Coupon.ends_at.is_(None), Coupon.ends_at > func.now()),
            )
            .order_by(Coupon.min_subtotal_minor, Coupon.code)
            .limit(20)
        ).all()
        return CouponOffers(
            coupons=[
                CouponOffer(code=c.code, title=_title(c), condition=_condition(c))
                for c in rows
                if _problem(session, c, customer.user_id) is None
            ]
        )


# --- For staff


class NewCoupon(BaseModel):
    code: NewCode
    kind: Literal["PERCENT", "FLAT", "FREE_DELIVERY"]
    value: Rupees = Field(0, description="Percent off, or rupees off; unused for free delivery")
    max_discount: Rupees | None = Field(None, description="Only for `PERCENT`")
    min_order: Rupees = Field(0, description="Smallest value of the food, before the discount")
    starts_at: AwareDatetime | None = Field(None, description="Now when left out")
    ends_at: AwareDatetime | None = None
    max_uses: Annotated[int, Field(ge=1, le=10_000_000)] | None = None
    max_uses_per_customer: Annotated[int, Field(ge=1, le=1000)] | None = 1
    first_order_only: bool = False
    is_listed: bool = Field(True, description="Shown to every customer at checkout")
    note: text(200) | None = Field(None, description="For staff only")  # type: ignore[valid-type]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.kind == "PERCENT" and not (self.value.is_integer() and 1 <= self.value <= 90):
            raise ValueError("percent off must be a whole number from 1 to 90")
        if self.kind == "FLAT" and self.value < 1:
            raise ValueError("rupees off must be at least 1")
        if self.kind != "PERCENT" and self.max_discount is not None:
            raise ValueError("max_discount only applies to a percentage")
        if self.max_discount is not None and self.max_discount < 1:
            raise ValueError("max_discount must be at least 1")
        if self.ends_at and self.starts_at and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class CouponChange(BaseModel):
    is_active: bool


class StaffCoupon(CouponOffer):
    id: uuid.UUID
    note: str | None
    is_active: bool
    is_listed: bool
    starts_at: UtcDatetime
    ends_at: UtcDatetime | None
    max_uses: int | None
    max_uses_per_customer: int | None
    uses: int = Field(description="Orders that were not cancelled")
    discounts: Money = Field(description="Given away on those orders")


class StaffCoupons(BaseModel):
    coupons: list[StaffCoupon]
    has_more: bool


def _staff_views(session: Session, rows: list[Coupon]) -> list[StaffCoupon]:
    totals = {
        key: (uses, given)
        for key, uses, given in session.execute(
            select(Order.coupon_id, func.count(Order.id), func.sum(Order.discount_minor))
            .where(Order.coupon_id.in_([c.id for c in rows]), Order.status != "CANCELLED")
            .group_by(Order.coupon_id)
        )
    }
    return [
        StaffCoupon(
            code=c.code,
            title=_title(c),
            condition=_condition(c),
            id=c.id,
            note=c.note,
            is_active=c.is_active,
            is_listed=c.is_listed,
            starts_at=c.starts_at,
            ends_at=c.ends_at,
            max_uses=c.max_uses,
            max_uses_per_customer=c.max_uses_per_customer,
            uses=totals.get(c.id, (0, 0))[0],
            discounts=to_major(int(totals.get(c.id, (0, 0))[1])),
        )
        for c in rows
    ]


@router.get("/api/staff/coupons", summary="Every coupon and its use", responses=errors(401, 403))
def all_coupons(_: Support, limit: Limit = 50, offset: Offset = 0) -> StaffCoupons:
    """Newest first."""
    with transaction() as session:
        rows = session.scalars(
            select(Coupon)
            .order_by(Coupon.created_at.desc(), Coupon.id)
            .limit(limit + 1)
            .offset(offset)
        ).all()
        shown, has_more = page(rows, limit)
        return StaffCoupons(coupons=_staff_views(session, list(shown)), has_more=has_more)


@router.post(
    "/api/staff/coupons",
    status_code=201,
    summary="Create a coupon",
    responses=errors(401, 403, 409),
)
def create_coupon(body: NewCoupon, staff: Operations) -> StaffCoupon:
    """Its terms cannot be changed afterwards, so customers always get what they were shown."""
    percent = body.kind == "PERCENT"
    values = {
        "code": body.code,
        "kind": body.kind,
        "value": 0
        if body.kind == "FREE_DELIVERY"
        else round(body.value if percent else body.value * 100),
        "max_discount_minor": None if body.max_discount is None else round(body.max_discount * 100),
        "min_subtotal_minor": round(body.min_order * 100),
        "starts_at": body.starts_at or func.now(),
        "ends_at": body.ends_at,
        "max_uses": body.max_uses,
        "max_uses_per_customer": body.max_uses_per_customer,
        "first_order_only": body.first_order_only,
        "is_listed": body.is_listed,
        "note": body.note,
        "created_by_user_id": staff.user_id,
    }
    with transaction() as session:
        coupon = session.scalar(
            insert(Coupon).values(**values).on_conflict_do_nothing().returning(Coupon)
        )
        if coupon is None:
            raise ConflictError(f"There is already a coupon {body.code}", code="COUPON_EXISTS")
        audit(session, staff, "coupon.create", "coupon", coupon.id, code=coupon.code)
        return _staff_views(session, [coupon])[0]


@router.patch(
    "/api/staff/coupons/{coupon_id}",
    summary="Stop or restart a coupon",
    responses=errors(401, 403, 404),
)
def change_coupon(coupon_id: uuid.UUID, body: CouponChange, staff: Operations) -> StaffCoupon:
    """Orders already placed keep their discount."""
    with transaction() as session:
        coupon = session.get(Coupon, coupon_id, with_for_update=True)
        if coupon is None:
            raise NotFoundError("Coupon not found")
        if coupon.is_active != body.is_active:
            coupon.is_active = body.is_active
            action = "coupon.restart" if body.is_active else "coupon.stop"
            audit(session, staff, action, "coupon", coupon.id, code=coupon.code)
        session.flush()
        return _staff_views(session, [coupon])[0]

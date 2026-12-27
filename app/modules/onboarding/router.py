"""How restaurants and riders apply to trade (Document 11, Section 3)."""

import re
import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.types import GeoLatitude, Longitude, UtcDatetime, errors, text
from app.errors import BadRequestError, ConflictError, NotFoundError
from app.infrastructure.database import transaction
from app.models import Restaurant, Rider, User
from app.modules.auth.dependencies import Principal, require
from app.modules.auth.schemas import ApprovalStatus

router = APIRouter(prefix="/api", tags=["onboarding"])
RIDER_CAPACITY = 2

VehicleType = Literal["BICYCLE", "SCOOTER", "MOTORCYCLE", "ELECTRIC"]


def _code(pattern: str, message: str) -> AfterValidator:
    def check(value: str) -> str:
        compact = re.sub(r"[\s\-]", "", value).upper()
        if not re.fullmatch(pattern, compact):
            raise ValueError(message)
        return compact

    return AfterValidator(check)


Short = Annotated[str, StringConstraints(max_length=40)]
FoodLicence = Annotated[Short, _code(r"[0-9]{14}", "enter the 14 digits of your FSSAI licence")]
TaxNumber = Annotated[
    Short,
    _code(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]", "enter a 15-character GSTIN"),
]
VehicleNumber = Annotated[
    Short, _code(r"[A-Z]{2}[0-9]{1,2}[A-Z]{0,3}[0-9]{4}", "enter a number like TS09AB1234")
]
DrivingLicence = Annotated[
    Short, _code(r"[A-Z]{2}[0-9]{2}[0-9]{4}[0-9]{7}", "enter a number like TS0920150001234")
]


class Decision(BaseModel):
    status: ApprovalStatus
    review_note: str | None
    submitted_at: UtcDatetime


class RestaurantApplication(BaseModel):
    name: text(200)  # type: ignore[valid-type]
    address: text(500)  # type: ignore[valid-type]
    lat: GeoLatitude
    lng: Longitude
    licence_number: FoodLicence = Field(examples=["13620011000123"])
    tax_number: TaxNumber | None = None


class RestaurantApplicationStatus(Decision):
    restaurant_id: uuid.UUID
    name: str
    address: str
    lat: float
    lng: float
    licence_number: str | None
    tax_number: str | None


class RiderApplication(BaseModel):
    vehicle_type: VehicleType
    vehicle_number: VehicleNumber | None = Field(None, examples=["TS09AB1234"])
    licence_number: DrivingLicence | None = Field(None, examples=["TS0920150001234"])

    @model_validator(mode="after")
    def _motor_vehicles_need_papers(self) -> Self:
        if self.vehicle_type == "BICYCLE":
            self.vehicle_number = self.licence_number = None
        elif self.vehicle_number is None or self.licence_number is None:
            raise ValueError("vehicle_number and licence_number are required for this vehicle")
        return self


class RiderApplicationStatus(Decision):
    rider_id: uuid.UUID
    vehicle_type: VehicleType | None
    vehicle_number: str | None
    licence_number: str | None


Owner = Annotated[Principal, Depends(require("RESTAURANT"))]
RiderUser = Annotated[Principal, Depends(require("RIDER"))]


@router.get(
    "/restaurant/application", summary="My application to sell", responses=errors(401, 403, 404)
)
def restaurant_application(owner: Owner) -> RestaurantApplicationStatus:
    with transaction() as session:
        row = session.scalar(select(Restaurant).where(Restaurant.user_id == owner.user_id))
    if row is None:
        raise NotFoundError("You have not applied yet", code="NOT_APPLIED")
    return _restaurant_status(row)


@router.put(
    "/restaurant/application",
    summary="Apply to sell, or correct an application",
    responses=errors(400, 401, 403, 409),
)
def apply_as_restaurant(body: RestaurantApplication, owner: Owner) -> RestaurantApplicationStatus:
    """Can be changed until it is approved. The menu can be prepared while waiting."""
    with transaction() as session:
        _lock_account(session, owner)
        row = session.scalar(select(Restaurant).where(Restaurant.user_id == owner.user_id))
        if row is None:
            row = Restaurant(user_id=owner.user_id)
            session.add(row)
        _reopen(session, row)
        row.name, row.address_text = body.name, body.address
        row.latitude, row.longitude = body.lat, body.lng
        row.licence_number, row.tax_number = body.licence_number, body.tax_number
        session.flush()
        return _restaurant_status(row)


@router.get("/rider/application", summary="My application to ride", responses=errors(401, 403, 404))
def rider_application(rider: RiderUser) -> RiderApplicationStatus:
    with transaction() as session:
        row = session.scalar(select(Rider).where(Rider.user_id == rider.user_id))
    if row is None:
        raise NotFoundError("You have not applied yet", code="NOT_APPLIED")
    return _rider_status(row)


@router.put(
    "/rider/application",
    summary="Apply to ride, or correct an application",
    responses=errors(400, 401, 403, 409),
)
def apply_as_rider(body: RiderApplication, rider: RiderUser) -> RiderApplicationStatus:
    with transaction() as session:
        _lock_account(session, rider)
        row = session.scalar(select(Rider).where(Rider.user_id == rider.user_id))
        if row is None:
            row = Rider(user_id=rider.user_id, capacity=RIDER_CAPACITY)
            session.add(row)
        _reopen(session, row)
        row.vehicle_type = body.vehicle_type
        row.vehicle_number, row.licence_number = body.vehicle_number, body.licence_number
        session.flush()
        return _rider_status(row)


def _lock_account(session: Session, principal: Principal) -> None:
    """So that two submissions, or a submission and a decision, cannot overlap."""
    user = session.get_one(User, principal.user_id, with_for_update=True)
    if not user.full_name or not user.phone:  # Google gives a name at most
        raise BadRequestError("Add your name and mobile number first", code="PROFILE_INCOMPLETE")


def _reopen(session: Session, row: Restaurant | Rider) -> None:
    if row.approval_status in ("APPROVED", "SUSPENDED"):
        raise ConflictError(
            "These details were already reviewed. Contact support to change them.",
            code="ALREADY_REVIEWED",
        )
    now: datetime = session.scalars(select(func.clock_timestamp())).one()
    row.approval_status, row.submitted_at, row.review_note = "PENDING", now, None


def _restaurant_status(row: Restaurant) -> RestaurantApplicationStatus:
    return RestaurantApplicationStatus.model_validate(
        {
            "restaurant_id": row.id,
            "status": row.approval_status,
            "review_note": row.review_note,
            "submitted_at": row.submitted_at,
            "name": row.name,
            "address": row.address_text,
            "lat": row.latitude,
            "lng": row.longitude,
            "licence_number": row.licence_number,
            "tax_number": row.tax_number,
        }
    )


def _rider_status(row: Rider) -> RiderApplicationStatus:
    return RiderApplicationStatus.model_validate(
        {
            "rider_id": row.id,
            "status": row.approval_status,
            "review_note": row.review_note,
            "submitted_at": row.submitted_at,
            "vehicle_type": row.vehicle_type,
            "vehicle_number": row.vehicle_number,
            "licence_number": row.licence_number,
        }
    )

"""A customer's saved addresses."""

import uuid
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.types import GeoLatitude, Longitude, errors, text
from app.errors import ConflictError, NotFoundError
from app.infrastructure.database import transaction
from app.models import CustomerAddress, User
from app.modules.auth.dependencies import CurrentCustomer

router = APIRouter(prefix="/api/customer", tags=["customers"])
MAX_ADDRESSES = 20


class AddressBody(BaseModel):
    label: Annotated[text(40), Field(examples=["Home"])]  # type: ignore[valid-type]
    address: text(500)  # type: ignore[valid-type]
    lat: GeoLatitude
    lng: Longitude


class AddressResponse(AddressBody):
    id: uuid.UUID


class AddressesResponse(BaseModel):
    addresses: list[AddressResponse]


def _view(row: CustomerAddress) -> AddressResponse:
    return AddressResponse(
        id=row.id, label=row.label, address=row.address_text, lat=row.latitude, lng=row.longitude
    )


@router.get("/addresses", summary="My saved addresses", responses=errors(401, 403))
def list_addresses(customer: CurrentCustomer) -> AddressesResponse:
    with transaction() as session:
        rows = session.scalars(
            select(CustomerAddress)
            .where(CustomerAddress.user_id == customer.user_id)
            .order_by(CustomerAddress.created_at, CustomerAddress.id)
        ).all()
    return AddressesResponse(addresses=[_view(row) for row in rows])


@router.post(
    "/addresses", status_code=201, summary="Save an address", responses=errors(401, 403, 409)
)
def add_address(body: AddressBody, customer: CurrentCustomer) -> AddressResponse:
    with transaction() as session:
        # Locked, so parallel requests cannot pass the limit together.
        session.get_one(User, customer.user_id, with_for_update=True)
        count = session.scalar(
            select(func.count(CustomerAddress.id)).where(
                CustomerAddress.user_id == customer.user_id
            )
        )
        if (count or 0) >= MAX_ADDRESSES:
            raise ConflictError(f"You can save up to {MAX_ADDRESSES} addresses")
        row = CustomerAddress(user_id=customer.user_id)
        _fill(row, body)
        session.add(row)
        session.flush()
        return _view(row)


@router.put("/addresses/{address_id}", summary="Change an address", responses=errors(401, 403, 404))
def change_address(
    address_id: uuid.UUID, body: AddressBody, customer: CurrentCustomer
) -> AddressResponse:
    """Orders already placed keep the address they were given."""
    with transaction() as session:
        row = session.get(CustomerAddress, address_id)
        if row is None or row.user_id != customer.user_id:
            raise NotFoundError("Address not found")
        _fill(row, body)
        return _view(row)


@router.delete(
    "/addresses/{address_id}",
    status_code=204,
    summary="Forget an address",
    responses=errors(401, 403, 404),
)
def delete_address(address_id: uuid.UUID, customer: CurrentCustomer) -> None:
    with transaction() as session:
        row = session.get(CustomerAddress, address_id)
        if row is None or row.user_id != customer.user_id:
            raise NotFoundError("Address not found")
        session.delete(row)


def _fill(row: CustomerAddress, body: AddressBody) -> None:
    row.label, row.address_text = body.label, body.address
    row.latitude, row.longitude = body.lat, body.lng

"""What staff do: approve businesses, look after accounts, and manage each other."""

import uuid
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.types import Limit, Offset, UtcDatetime, errors, page, text
from app.errors import ConflictError, NotFoundError
from app.infrastructure.database import transaction
from app.infrastructure.email import send_email
from app.models import AuditEntry, Restaurant, Rider, User
from app.modules.auth import sessions
from app.modules.auth.dependencies import Principal, require_staff
from app.modules.auth.schemas import ApprovalStatus, Email, Name

router = APIRouter(prefix="/api/staff", tags=["staff"])

Support = Annotated[Principal, Depends(require_staff("SUPPORT"))]
Operations = Annotated[Principal, Depends(require_staff("OPERATIONS"))]
SuperAdmin = Annotated[Principal, Depends(require_staff("SUPER_ADMIN"))]

Kind = Literal["restaurant", "rider"]
StaffRole = Literal["SUPPORT", "OPERATIONS", "SUPER_ADMIN"]
# Accounts of the evaluation hook are not people.
_SYSTEM_EMAILS = "%@eval.invalid"


def audit(
    session: Session,
    actor: Principal,
    action: str,
    subject_type: str,
    subject_id: uuid.UUID,
    **details: Any,
) -> None:
    """In the same transaction as the change, so neither exists without the other."""
    session.add(
        AuditEntry(
            actor_user_id=actor.user_id,
            action=action,
            subject_type=subject_type,
            subject_id=subject_id,
            details=details,
        )
    )


# --- Applications


class Application(BaseModel):
    kind: Kind
    id: uuid.UUID
    status: ApprovalStatus
    submitted_at: UtcDatetime
    reviewed_at: UtcDatetime | None
    review_note: str | None
    person: str | None
    email: str | None
    phone: str | None
    name: str | None = Field(description="Restaurant name; null for riders")
    address: str | None = None
    lat: float | None = None
    lng: float | None = None
    licence_number: str | None
    tax_number: str | None = None
    vehicle_type: str | None = None
    vehicle_number: str | None = None


class Applications(BaseModel):
    total: int
    applications: list[Application]


class ReviewRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT", "SUSPEND", "REINSTATE"]
    note: text(500) | None = Field(None, description="Shown to the applicant")  # type: ignore[valid-type]

    @model_validator(mode="after")
    def _explain_refusals(self) -> Self:
        if self.decision in ("REJECT", "SUSPEND") and self.note is None:
            raise ValueError("note is required, so the applicant knows what to do")
        return self


# decision -> (required status, new status)
_DECISIONS = {
    "APPROVE": ("PENDING", "APPROVED"),
    "REJECT": ("PENDING", "REJECTED"),
    "SUSPEND": ("APPROVED", "SUSPENDED"),
    "REINSTATE": ("SUSPENDED", "APPROVED"),
}


@router.get("/applications", summary="Restaurants or riders by status", responses=errors(401, 403))
def applications(
    _: Support,
    kind: Kind,
    status: ApprovalStatus = "PENDING",
    limit: Limit = 50,
    offset: Offset = 0,
) -> Applications:
    """Waiting applications come oldest first, everything else newest first."""
    model: type[Restaurant] | type[Rider] = Restaurant if kind == "restaurant" else Rider
    shown = (model.approval_status == status, User.email.not_like(_SYSTEM_EMAILS))
    order = model.submitted_at if status == "PENDING" else model.submitted_at.desc()
    with transaction() as session:
        total = session.scalar(
            select(func.count(model.id)).join(User, User.id == model.user_id).where(*shown)
        )
        rows = session.execute(
            select(model, User)
            .join(User, User.id == model.user_id)
            .where(*shown)
            .order_by(order, model.id)
            .limit(limit)
            .offset(offset)
        ).all()
    return Applications(total=total or 0, applications=[_application(b, u) for b, u in rows])


@router.post(
    "/applications/{kind}/{business_id}",
    summary="Approve, reject, suspend, or reinstate",
    responses=errors(401, 403, 404, 409),
)
def review(
    kind: Kind,
    business_id: uuid.UUID,
    body: ReviewRequest,
    staff: Operations,
    tasks: BackgroundTasks,
) -> Application:
    """Suspending stops new orders at once. Orders already accepted can still be finished."""
    model: type[Restaurant] | type[Rider] = Restaurant if kind == "restaurant" else Rider
    required, result = _DECISIONS[body.decision]
    with transaction() as session:
        user_id = session.scalar(select(model.user_id).where(model.id == business_id))
        if user_id is None:
            raise NotFoundError("Application not found")
        # The account first, in the order the applicant's own changes lock it.
        user = session.get_one(User, user_id, with_for_update=True)
        business: Restaurant | Rider = (
            session.get_one(Restaurant, business_id, with_for_update=True)
            if kind == "restaurant"
            else session.get_one(Rider, business_id, with_for_update=True)
        )
        if business.approval_status != required:
            raise ConflictError(
                f"This is {business.approval_status.lower()} now. Reload to see the latest.",
                code="ALREADY_REVIEWED",
            )
        business.approval_status = result
        business.review_note = body.note
        business.reviewed_at = session.scalars(select(func.clock_timestamp())).one()
        business.reviewed_by_user_id = staff.user_id
        if isinstance(business, Restaurant):
            business.is_active = result == "APPROVED"
        else:
            business.is_enabled = result == "APPROVED"
        audit(session, staff, f"{kind}.{body.decision.lower()}", kind, business_id, note=body.note)
        session.flush()
        view = _application(business, user)
    if user.email:
        subject, text_body = _news(kind, body)
        tasks.add_task(send_email, user.email, subject, text_body)
    return view


def _news(kind: Kind, body: ReviewRequest) -> tuple[str, str]:
    reason = f"\n\n{body.note}" if body.note else ""
    match body.decision:
        case "APPROVE" | "REINSTATE":
            next_step = (
                "Customers can order from you as soon as a dish is on sale."
                if kind == "restaurant"
                else "Sign in and go online to get your first offer."
            )
            return "You're approved on Tomato Live", f"Your {kind} account is live. {next_step}"
        case "REJECT":
            return (
                "Your Tomato Live application needs a change",
                f"We could not approve your application yet.{reason}\n\n"
                "Sign in, correct it, and send it again.",
            )
        case _:
            return (
                "Your Tomato Live account is suspended",
                f"You will not get new orders for now.{reason}",
            )


def _application(business: Restaurant | Rider, user: User) -> Application:
    common = {
        "id": business.id,
        "status": business.approval_status,
        "submitted_at": business.submitted_at,
        "reviewed_at": business.reviewed_at,
        "review_note": business.review_note,
        "person": user.full_name,
        "email": user.email,
        "phone": user.phone,
        "licence_number": business.licence_number,
    }
    if isinstance(business, Restaurant):
        extra: dict[str, Any] = {
            "kind": "restaurant",
            "name": business.name,
            "address": business.address_text,
            "lat": business.latitude,
            "lng": business.longitude,
            "tax_number": business.tax_number,
        }
    else:
        extra = {
            "kind": "rider",
            "name": None,
            "vehicle_type": business.vehicle_type,
            "vehicle_number": business.vehicle_number,
        }
    return Application.model_validate(common | extra)


# --- Customers


class Account(BaseModel):
    id: uuid.UUID
    name: str | None
    email: str | None
    phone: str | None
    is_active: bool
    created_at: UtcDatetime


class Accounts(BaseModel):
    accounts: list[Account]
    has_more: bool


class BlockRequest(BaseModel):
    reason: text(500)  # type: ignore[valid-type]


@router.get("/customers", summary="Find customers", responses=errors(401, 403))
def customers(
    _: Support, q: Annotated[str, Query(max_length=100)] = "", limit: Limit = 50, offset: Offset = 0
) -> Accounts:
    """By part of a name, email, or phone number; newest first."""
    query = select(User).where(User.role == "CUSTOMER", User.email.not_like(_SYSTEM_EMAILS))
    if wanted := q.replace("\x00", "").strip():
        query = query.where(
            or_(
                *(
                    column.icontains(wanted, autoescape=True)
                    for column in (User.full_name, User.email, User.phone)
                )
            )
        )
    with transaction() as session:
        rows = session.scalars(
            query.order_by(User.created_at.desc(), User.id).limit(limit + 1).offset(offset)
        ).all()
    shown, has_more = page(rows, limit)
    return Accounts(accounts=[_account(user) for user in shown], has_more=has_more)


@router.post(
    "/customers/{user_id}/block",
    summary="Block a customer and sign them out",
    responses=errors(401, 403, 404),
)
def block(user_id: uuid.UUID, body: BlockRequest, staff: Operations) -> Account:
    return _set_active(staff, user_id, False, body.reason)


@router.post(
    "/customers/{user_id}/unblock", summary="Unblock a customer", responses=errors(401, 403, 404)
)
def unblock(user_id: uuid.UUID, body: BlockRequest, staff: Operations) -> Account:
    return _set_active(staff, user_id, True, body.reason)


def _set_active(staff: Principal, user_id: uuid.UUID, active: bool, reason: str) -> Account:
    with transaction() as session:
        user = session.get(User, user_id, with_for_update=True)
        if user is None or user.role != "CUSTOMER":
            raise NotFoundError("Customer not found")
        if user.is_active != active:
            user.is_active = active
            sessions.close_all(session, user_id)
            action = "customer.unblock" if active else "customer.block"
            audit(session, staff, action, "customer", user_id, reason=reason)
        return _account(user)


def _account(user: User) -> Account:
    return Account(
        id=user.id,
        name=user.full_name,
        email=user.email,
        phone=user.phone,
        is_active=user.is_active,
        created_at=user.created_at,
    )


# --- The team


class Member(BaseModel):
    id: uuid.UUID
    name: str | None
    email: str | None
    staff_role: StaffRole
    is_active: bool
    two_step_ready: bool


class Team(BaseModel):
    members: list[Member]


class Invitation(BaseModel):
    email: Email
    name: Name
    staff_role: StaffRole


class MemberChange(BaseModel):
    """Fields left out keep their value."""

    staff_role: StaffRole | None = None
    is_active: bool | None = None


@router.get("/team", summary="Everyone with staff access", responses=errors(401, 403))
def team(_: SuperAdmin) -> Team:
    with transaction() as session:
        rows = session.scalars(
            select(User).where(User.role == "ADMIN").order_by(User.created_at, User.id)
        ).all()
    return Team(members=[_member(user) for user in rows])


@router.post(
    "/team", status_code=201, summary="Give someone staff access", responses=errors(401, 403, 409)
)
def invite(body: Invitation, staff: SuperAdmin, tasks: BackgroundTasks) -> Member:
    """They choose a password through "Forgot password", then link an authenticator app."""
    with transaction() as session:
        user_id = session.scalar(
            insert(User)
            .values(email=body.email, full_name=body.name, role="ADMIN", staff_role=body.staff_role)
            .on_conflict_do_nothing()
            .returning(User.id)
        )
        if user_id is None:
            raise ConflictError("This person already has staff access")
        audit(session, staff, "team.invite", "staff", user_id, staff_role=body.staff_role)
        member = _member(session.get_one(User, user_id))
    tasks.add_task(
        send_email,
        body.email,
        "You have staff access to Tomato Live",
        f"Hello {body.name},\n\nOpen the operations page (/ops) and choose "
        '"Set or reset password" with this email address. You will then link an '
        "authenticator app.",
    )
    return member


@router.patch(
    "/team/{user_id}", summary="Change staff access", responses=errors(401, 403, 404, 409)
)
def change_member(user_id: uuid.UUID, body: MemberChange, staff: SuperAdmin) -> Member:
    """Nobody can change their own access, so there is always a super admin left."""
    with transaction() as session:
        user = _colleague(session, staff, user_id)
        if body.staff_role is not None:
            user.staff_role = body.staff_role
        if body.is_active is not None:
            user.is_active = body.is_active
        sessions.close_all(session, user_id)
        audit(session, staff, "team.change", "staff", user_id, **body.model_dump(exclude_none=True))
        return _member(user)


@router.post(
    "/team/{user_id}/reset-two-step",
    summary="Let someone link a new authenticator app",
    responses=errors(401, 403, 404, 409),
)
def reset_two_step(user_id: uuid.UUID, staff: SuperAdmin) -> Member:
    with transaction() as session:
        user = _colleague(session, staff, user_id)
        user.totp_secret = user.totp_last_step = None
        sessions.close_all(session, user_id)
        audit(session, staff, "team.reset_two_step", "staff", user_id)
        return _member(user)


def _colleague(session: Session, staff: Principal, user_id: uuid.UUID) -> User:
    if user_id == staff.user_id:
        raise ConflictError("Ask another super admin to change your own access")
    # Lock both in one order: two super admins removing each other must not both succeed.
    locked = {
        user.id: user
        for user in session.scalars(
            select(User)
            .where(User.id.in_((staff.user_id, user_id)), User.role == "ADMIN")
            .order_by(User.id)
            .with_for_update()
        )
    }
    me = locked.get(staff.user_id)
    if me is None or not me.is_active or me.staff_role != "SUPER_ADMIN":
        raise ConflictError("Your own access has just changed. Reload the page.")
    if user_id not in locked:
        raise NotFoundError("Staff member not found")
    return locked[user_id]


def _member(user: User) -> Member:
    return Member.model_validate(
        {
            "id": user.id,
            "name": user.full_name,
            "email": user.email,
            "staff_role": user.staff_role,
            "is_active": user.is_active,
            "two_step_ready": user.totp_secret is not None,
        }
    )


# --- The audit log


class AuditItem(BaseModel):
    id: uuid.UUID
    at: UtcDatetime
    actor: str | None
    action: str
    subject_type: str
    subject_id: uuid.UUID
    details: dict[str, Any]


class AuditLog(BaseModel):
    entries: list[AuditItem]
    has_more: bool


@router.get("/audit", summary="What staff changed", responses=errors(401, 403))
def audit_log(_: SuperAdmin, limit: Limit = 50, offset: Offset = 0) -> AuditLog:
    with transaction() as session:
        rows = session.execute(
            select(AuditEntry, User.full_name, User.email)
            .join(User, User.id == AuditEntry.actor_user_id)
            .order_by(AuditEntry.occurred_at.desc(), AuditEntry.id)
            .limit(limit + 1)
            .offset(offset)
        ).all()
    shown, has_more = page(rows, limit)
    return AuditLog(
        has_more=has_more,
        entries=[
            AuditItem(
                id=entry.id,
                at=entry.occurred_at,
                actor=name or email,
                action=entry.action,
                subject_type=entry.subject_type,
                subject_id=entry.subject_id,
                details=entry.details,
            )
            for entry, name, email in shown
        ],
    )

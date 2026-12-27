"""One-time codes (Document 11, Section 5)."""

import hmac
import secrets
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from app.errors import BadRequestError
from app.infrastructure.database import transaction
from app.infrastructure.limits import guard
from app.models import AuthCode
from app.modules.auth.security import keyed_hash

LIFETIME = timedelta(minutes=10)
MAX_TRIES = 5
HOUR, DAY = 3600, 86400


def count_request(role: str, email: str) -> None:
    """Before looking for the account, so the limit says nothing about whether it exists."""
    guard("codes-hour", f"{role}:{email}", 5, HOUR)
    guard("codes-day", f"{role}:{email}", 20, DAY)


def issue(
    purpose: str, role: str, email: str, details: dict[str, Any], code: str | None = None
) -> tuple[uuid.UUID, str]:
    request_id, code = uuid.uuid4(), code or f"{secrets.randbelow(1_000_000):06}"
    with transaction() as session:
        session.add(
            AuthCode(
                id=request_id,
                purpose=purpose,
                role=role,
                email=email,
                code_hash=_hash(request_id, code),
                details=details,
                expires_at=func.now() + LIFETIME,
            )
        )
    return request_id, code


def redeem(request_id: uuid.UUID, code: str, purpose: str, role: str) -> AuthCode:
    """Uses the code up. A wrong try is committed before the refusal, so it always counts."""
    with transaction() as session:
        row = session.get(AuthCode, request_id, with_for_update=True)
        now = session.scalars(select(func.clock_timestamp())).one()
        if (
            row is not None
            and (row.purpose, row.role) == (purpose, role)
            and row.used_at is None
            and row.expires_at > now
            and row.tries < MAX_TRIES
        ):
            row.tries += 1
            if hmac.compare_digest(row.code_hash, _hash(request_id, code)):
                row.used_at = now
                return row
    raise BadRequestError(
        "That code is wrong or has expired. Check the latest email, or ask for a new code.",
        code="CODE_INVALID",
    )


def _hash(request_id: uuid.UUID, code: str) -> str:
    return keyed_hash(f"{request_id}:{code}")

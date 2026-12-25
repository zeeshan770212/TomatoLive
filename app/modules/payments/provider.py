"""Everything specific to the mock payment provider: signature scheme and amount unit."""

import hashlib
import hmac
import re
import time
from decimal import Decimal

from app.errors import UnauthorizedError

PROVIDER = "tomato_mock"
_TIMESTAMP = re.compile(r"[0-9]{1,12}")
_DIGEST = re.compile(r"[0-9a-fA-F]{64}")


def sign(secret: str, timestamp: str, body: bytes) -> str:
    message = timestamp.encode("ascii") + b"." + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify_signature(header: str | None, body: bytes, secret: str, tolerance: int) -> int:
    """Check `t=<unix seconds>,v1=<hex>` against the raw body and return the timestamp."""
    fields: dict[str, str] = {}
    for part in (header or "").split(","):
        name, _, value = part.strip().partition("=")
        if name in fields:
            raise _bad_signature()
        fields[name] = value
    timestamp, digest = fields.get("t", ""), fields.get("v1", "")
    if not _TIMESTAMP.fullmatch(timestamp) or not _DIGEST.fullmatch(digest):
        raise _bad_signature()
    if abs(time.time() - int(timestamp)) > tolerance:
        raise UnauthorizedError(
            "The webhook timestamp is outside the allowed window", code="WEBHOOK_TIMESTAMP_INVALID"
        )
    if not hmac.compare_digest(sign(secret, timestamp, body), digest.lower()):
        raise _bad_signature()
    return int(timestamp)


def _bad_signature() -> UnauthorizedError:
    return UnauthorizedError(
        "The webhook signature is missing or invalid", code="INVALID_WEBHOOK_SIGNATURE"
    )


def to_minor(amount: Decimal) -> int:
    """The provider sends major units, the same unit as an order's `total`."""
    minor = amount * 100
    if minor != minor.to_integral_value():
        raise ValueError("amount has more than two decimal places")
    return int(minor)

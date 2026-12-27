"""The order state machine as data (Document 03, Sections 6 to 8)."""

from app.errors import ConflictError, ForbiddenError

# (current, requested) -> roles that may make the move. Admin moves are audited overrides.
TRANSITIONS: dict[tuple[str, str], frozenset[str]] = {
    ("PLACED", "ACCEPTED"): frozenset({"RESTAURANT", "ADMIN"}),
    ("ACCEPTED", "READY"): frozenset({"RESTAURANT", "ADMIN"}),
    ("READY", "PICKED_UP"): frozenset({"RIDER", "ADMIN"}),
    ("PICKED_UP", "DELIVERED"): frozenset({"RIDER", "ADMIN"}),
    ("PLACED", "CANCELLED"): frozenset({"CUSTOMER", "RESTAURANT", "ADMIN"}),
    ("ACCEPTED", "CANCELLED"): frozenset({"RESTAURANT", "ADMIN"}),
    ("READY", "CANCELLED"): frozenset({"RESTAURANT", "ADMIN"}),
}


def _may_ever_request(role: str, requested: str) -> bool:
    return any(to == requested and role in roles for (_, to), roles in TRANSITIONS.items())


def check_transition(current: str, requested: str, role: str) -> bool:
    """True if the move should be applied, False if the order is already there.

    Raises 403 when the role can never make this move, and 409 when it could have, but not
    from the current status.
    """
    if current == requested and _may_ever_request(role, requested):
        return False
    allowed = TRANSITIONS.get((current, requested))
    if allowed and role in allowed:
        return True
    if (allowed or current == requested) and not _may_ever_request(role, requested):
        raise ForbiddenError("Your role may not make this status change")
    raise ConflictError(
        f"Order cannot move from {current} to {requested}",
        code="INVALID_STATE_TRANSITION",
        details={"current_status": current, "requested_status": requested},
    )

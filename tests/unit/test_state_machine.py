import pytest

from app.errors import AppError
from app.modules.orders.state_machine import check_transition

STATUSES = ("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED")
ROLES = ("CUSTOMER", "RESTAURANT", "RIDER", "ADMIN")

# Written out from Document 03 rather than derived from the code's own table.
ALLOWED = {
    ("PLACED", "ACCEPTED", "RESTAURANT"),
    ("PLACED", "ACCEPTED", "ADMIN"),
    ("ACCEPTED", "READY", "RESTAURANT"),
    ("ACCEPTED", "READY", "ADMIN"),
    ("READY", "PICKED_UP", "RIDER"),
    ("READY", "PICKED_UP", "ADMIN"),
    ("PICKED_UP", "DELIVERED", "RIDER"),
    ("PICKED_UP", "DELIVERED", "ADMIN"),
    ("PLACED", "CANCELLED", "CUSTOMER"),
    ("PLACED", "CANCELLED", "RESTAURANT"),
    ("PLACED", "CANCELLED", "ADMIN"),
    ("ACCEPTED", "CANCELLED", "RESTAURANT"),
    ("ACCEPTED", "CANCELLED", "ADMIN"),
    ("READY", "CANCELLED", "RESTAURANT"),
    ("READY", "CANCELLED", "ADMIN"),
}


@pytest.mark.parametrize("current", STATUSES)
@pytest.mark.parametrize("requested", STATUSES[1:])
@pytest.mark.parametrize("role", ROLES)
def test_every_combination(current: str, requested: str, role: str) -> None:
    if (current, requested, role) in ALLOWED:
        assert check_transition(current, requested, role) is True
        return
    may_ever = any(r == requested and who == role for _, r, who in ALLOWED)
    if current == requested and may_ever:
        assert check_transition(current, requested, role) is False
        return
    with pytest.raises(AppError) as error:
        check_transition(current, requested, role)
    edge = any((c, r) == (current, requested) for c, r, _ in ALLOWED)
    wrong_role = (edge or current == requested) and not may_ever
    assert error.value.status == (403 if wrong_role else 409)

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import AuthCode, MenuItem, Restaurant, Rider, User
from app.modules.auth import test_logins as logins
from tests.helpers import Api


@pytest.fixture
def switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "enable_test_logins", True)


def _customer(api: Api, email: str, code: str) -> int:
    sent = api.client.post("/api/auth/customer/code", json={"email": email}).json()
    body = {"request_id": sent["request_id"], "code": code}
    return api.client.post("/api/auth/customer/verify", json=body).status_code


def test_every_test_login_works(api: Api, switched_on: None, inbox: list[object]) -> None:
    logins.restore()
    # More often than the five codes an hour that real customers get.
    for _ in range(7):
        assert _customer(api, logins.CUSTOMER, logins.CUSTOMER_CODE) == 200
    assert inbox == []  # the address does not exist, so nothing is sent to it
    for portal, email in (("restaurant", logins.RESTAURANT), ("rider", logins.RIDER)):
        body = {"email": email, "password": logins.PASSWORD}
        assert api.client.post(f"/api/auth/{portal}/login", json=body).status_code == 200
    shown = api.client.get("/api/restaurants").json()
    assert "Charminar Test Kitchen" in str(shown)


def test_the_fixed_code_opens_no_other_account(api: Api, switched_on: None) -> None:
    assert _customer(api, "someone@example.com", logins.CUSTOMER_CODE) == 400


def test_the_fixed_code_is_worthless_when_switched_off(api: Api, inbox: list[object]) -> None:
    assert not get_settings().enable_test_logins
    assert _customer(api, logins.CUSTOMER, logins.CUSTOMER_CODE) == 400
    assert len(inbox) == 1
    with pytest.raises(SystemExit):
        logins.main()


def test_restoring_repairs_and_never_duplicates(api: Api, switched_on: None) -> None:
    logins.restore()
    with transaction() as session:
        rider = session.scalars(select(Rider)).one()
        rider.is_enabled, rider.approval_status = False, "SUSPENDED"
        session.scalars(select(User).where(User.role == "RIDER")).one().password_hash = "changed"
        session.scalars(select(Restaurant)).one().is_accepting_orders = False
    logins.restore()
    body = {"email": logins.RIDER, "password": logins.PASSWORD}
    assert api.client.post("/api/auth/rider/login", json=body).status_code == 200
    with transaction() as session:
        counts = [
            session.scalar(select(func.count()).select_from(m))
            for m in (User, Restaurant, Rider, MenuItem, AuthCode)
        ]
        assert counts == [3, 1, 1, len(logins.MENU), 0]
        assert session.scalars(select(Restaurant.is_accepting_orders)).one()
        assert session.scalars(select(Rider.is_enabled)).one()
        assert not session.scalars(select(User).where(User.role == "ADMIN")).all()

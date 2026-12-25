import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import update

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import User
from app.modules.auth.security import create_token
from tests.helpers import bearer, code
from tests.integration.conftest import Shop


def test_unusable_tokens_are_rejected(shop: Shop) -> None:
    user_id = uuid.UUID(shop.customer["id"])
    settings = get_settings()
    now = datetime.now(UTC)
    claims = {"sub": str(user_id), "role": "CUSTOMER", "iat": now, "exp": now + timedelta(hours=1)}
    secret = settings.jwt_secret_key.get_secret_value()
    tokens = {
        "garbage": "x.y.z",
        "expired": create_token(user_id, "CUSTOMER", timedelta(seconds=-1)),
        "other secret": jwt.encode(claims, "x" * 40, algorithm="HS256"),
        "unsigned": jwt.encode(claims, "", algorithm="none"),
        "no expiry": jwt.encode({k: v for k, v in claims.items() if k != "exp"}, secret),
        "escalated role": create_token(user_id, "ADMIN", timedelta(hours=1)),
        "unknown user": create_token(uuid.uuid4(), "CUSTOMER", timedelta(hours=1)),
        "bad subject": jwt.encode(claims | {"sub": "nobody"}, secret),
    }
    path = f"/api/orders/{shop.order()['id']}"
    for reason, token in tokens.items():
        response = shop.api.get(path, {"token": token})
        assert (response.status_code, code(response)) == (401, "UNAUTHORIZED"), reason
        assert response.headers["WWW-Authenticate"] == "Bearer"
    assert shop.api.client.get(path).status_code == 401
    assert shop.api.client.get(path, headers={"Authorization": "Basic eA=="}).status_code == 401


def test_disabling_an_account_stops_its_token(shop: Shop) -> None:
    order_id = shop.order()["id"]
    with transaction() as session:
        session.execute(update(User).values(is_active=False))
    assert shop.api.get(f"/api/orders/{order_id}", shop.customer).status_code == 401


@pytest.mark.parametrize("role", ["restaurant", "rider", "admin"])
def test_only_customers_create_orders(shop: Shop, role: str) -> None:
    response = shop.api.order(getattr(shop, role), {"restaurant_id": shop.restaurant["id"]})
    assert (response.status_code, code(response)) == (403, "FORBIDDEN")


def test_order_visibility(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    path = f"/api/orders/{order_id}"
    assert shop.api.get(path, shop.rider).status_code == 403
    shop.assign(order_id)
    for actor in (shop.customer, shop.restaurant, shop.rider, shop.admin):
        response = shop.api.get(path, actor)
        assert response.status_code == 200
        assert response.json()["rider_id"] == shop.rider["id"]
    for actor in (shop.other_customer, shop.other_restaurant, shop.other_rider):
        response = shop.api.get(path, actor)
        assert (response.status_code, code(response)) == (403, "FORBIDDEN")
        assert order_id not in response.text
    assert shop.api.get(path, shop.restaurant).json()["delivery_address"] is None
    assert shop.api.get(path, shop.rider).json()["delivery_address"]["lat"]


def test_bearer_scheme_is_case_insensitive(shop: Shop) -> None:
    path = f"/api/orders/{shop.order()['id']}"
    headers = {"Authorization": bearer(shop.customer)["Authorization"].replace("Bearer", "bearer")}
    assert shop.api.client.get(path, headers=headers).status_code == 200

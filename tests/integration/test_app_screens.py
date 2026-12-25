"""Endpoints that exist for the web app rather than for the brief."""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.web import mount_web
from app.config import get_settings
from app.infrastructure.database import transaction
from app.main import create_app
from app.models import Payment, Restaurant, User
from app.modules.dispatch.engine import dispatch
from tests.helpers import NEAR, bearer, code
from tests.integration.conftest import Shop

PLACE = {"name": "Corner Cafe", "address": "1 Lake Road", **NEAR}


def register(shop: Shop, role: str | None = None, **extra: Any) -> Any:
    body = {"email": f"{uuid.uuid4()}@example.test", "password": "long-enough-1", **extra}
    if role:
        body["role"] = role
    return shop.api.client.post("/api/auth/register", json=body)


def signed_up(shop: Shop, role: str, **extra: Any) -> dict[str, Any]:
    response = register(shop, role, **extra)
    assert response.status_code == 201, response.text
    actor = {"token": response.json()["access_token"]}
    me = shop.api.get("/api/auth/me", actor).json()
    return actor | {"id": me["rider_id"] or me["restaurant_id"] or me["id"], "me": me}


def test_each_role_can_sign_up(shop: Shop) -> None:
    assert signed_up(shop, "CUSTOMER")["me"]["role"] == "CUSTOMER"
    assert register(shop).json()["user"]["role"] == "CUSTOMER"
    owner = signed_up(shop, "RESTAURANT", restaurant=PLACE)
    assert owner["me"]["restaurant"] == PLACE
    assert signed_up(shop, "RIDER")["me"]["rider_id"]


@pytest.mark.parametrize(
    ("role", "extra"),
    [("ADMIN", {}), ("RESTAURANT", {}), ("RIDER", {"restaurant": PLACE})],
)
def test_bad_sign_ups_are_refused(shop: Shop, role: str, extra: dict[str, Any]) -> None:
    assert register(shop, role, **extra).status_code == 422


def test_a_taken_email_leaves_no_restaurant_behind(shop: Shop) -> None:
    body = {"email": "a@example.test", "password": "long-enough-1"}
    client = shop.api.client
    assert client.post("/api/auth/register", json=body).status_code == 201
    again = body | {"role": "RESTAURANT", "restaurant": PLACE}
    assert client.post("/api/auth/register", json=again).status_code == 409
    with transaction() as session:
        assert session.scalar(select(Restaurant).where(Restaurant.name == PLACE["name"])) is None


def menu(shop: Shop, owner: dict[str, Any], method: str, path: str = "", **body: Any) -> Any:
    url = f"/api/restaurants/{owner['id']}/menu{path}"
    return shop.api.client.request(method, url, json=body, headers=bearer(owner))


def test_a_restaurant_appears_once_it_has_a_menu(shop: Shop) -> None:
    def listed() -> list[dict[str, Any]]:
        response = shop.api.get("/api/restaurants", shop.customer)
        items: list[dict[str, Any]] = response.json()["restaurants"]
        return items

    owner = signed_up(shop, "RESTAURANT", restaurant=PLACE)
    assert listed() == []  # nor are the evaluation hook's restaurants shown
    added = menu(shop, owner, "POST", name="Soup", price=99.5)
    assert added.status_code == 201, added.text
    assert [(r["id"], r["item_count"], r["price_from"]) for r in listed()] == [
        (owner["id"], 1, 99.5)
    ]
    item = f"/{added.json()['id']}"
    assert menu(shop, owner, "PATCH", item, is_available=False).json()["name"] == "Soup"
    assert listed() == []
    path = f"/api/restaurants/{owner['id']}/menu"
    assert shop.api.get(path, shop.customer).json()["items"] == []
    assert len(shop.api.get(path, owner).json()["items"]) == 1
    changed = menu(shop, owner, "PATCH", item, price=120, is_available=True).json()
    assert (changed["price"], changed["is_available"]) == (120, True)


def test_menus_belong_to_their_restaurant(shop: Shop) -> None:
    mine = shop.api.get(f"/api/restaurants/{shop.restaurant['id']}/menu", shop.restaurant)
    item = f"/{mine.json()['items'][0]['id']}"
    intruder = shop.restaurant | {"token": shop.other_restaurant["token"]}
    assert menu(shop, intruder, "POST", name="X", price=1).status_code == 403
    assert menu(shop, intruder, "PATCH", item, price=1).status_code == 403
    assert menu(shop, shop.other_restaurant, "PATCH", item, price=1).status_code == 404
    customer = shop.restaurant | {"token": shop.customer["token"]}
    assert menu(shop, customer, "POST", name="X", price=1).status_code == 403


@pytest.mark.parametrize("price", [0, -5, 1.005, 100_001])
def test_bad_prices_are_refused(shop: Shop, price: float) -> None:
    assert menu(shop, shop.restaurant, "POST", name="X", price=price).status_code == 422


@pytest.mark.parametrize("price", [19.99, 0.07 + 1, 1234.56, 100_000])
def test_ordinary_prices_are_exact(shop: Shop, price: float) -> None:
    added = menu(shop, shop.restaurant, "POST", name="X", price=price)
    assert added.json()["price"] == round(price, 2)


def test_everyone_lists_only_their_own_orders(shop: Shop) -> None:
    done, live = shop.order_at("DELIVERED")["id"], shop.order_at("READY")["id"]

    def ids(actor: dict[str, Any], query: str = "") -> list[str]:
        response = shop.api.get(f"/api/orders{query}", actor)
        assert response.status_code == 200, response.text
        return [order["id"] for order in response.json()["orders"]]

    for actor in (shop.customer, shop.restaurant, shop.admin):
        assert ids(actor) == [live, done]
        assert ids(actor, "?active=true") == [live]
        assert ids(actor, "?active=false") == [done]
        assert ids(actor, "?limit=1") == [live]
    assert ids(shop.rider) == [done]  # nobody has been assigned the other one
    for actor in (shop.other_customer, shop.other_restaurant, shop.other_rider):
        assert ids(actor) == []
    listed = shop.api.get("/api/orders", shop.restaurant).json()["orders"][0]
    assert listed == shop.api.get(f"/api/orders/{live}", shop.restaurant).json()
    assert listed["delivery_address"] is None
    assert listed["restaurant"]["name"].startswith("Test Restaurant")


def checkout(shop: Shop, order_id: str, actor: dict[str, Any] | None = None) -> Any:
    return shop.api.client.post(
        "/api/payments/checkout",
        json={"order_id": order_id},
        headers=bearer(actor or shop.customer),
    )


def test_checkout_pays_once(shop: Shop) -> None:
    order_id = shop.order()["id"]
    with ThreadPoolExecutor(4) as pool:
        results = [r.json() for r in pool.map(lambda _: checkout(shop, order_id), range(4))]
    assert sorted(r["processed"] for r in results) == [False, False, False, True]
    order = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
    assert order["payment_status"] == "SUCCEEDED"
    with transaction() as session:
        assert session.scalar(select(func.count(Payment.id))) == 1


def test_checkout_is_only_for_the_customers_own_open_order(shop: Shop) -> None:
    order_id = shop.order()["id"]
    assert checkout(shop, order_id, shop.other_customer).status_code == 403
    assert checkout(shop, order_id, shop.restaurant).status_code == 403
    assert checkout(shop, str(uuid.uuid4())).status_code == 404
    assert shop.api.status(shop.customer, order_id, "CANCELLED").status_code == 200
    assert code(checkout(shop, order_id)) == "ORDER_CANCELLED"


def test_the_rider_dashboard_follows_an_order(shop: Shop) -> None:
    def board() -> dict[str, Any]:
        response = shop.api.get(f"/api/riders/{shop.rider['id']}/dashboard", shop.rider)
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    off = {"accepting_orders": False}
    url = f"/api/riders/{shop.other_rider['id']}"
    client = shop.api.client
    assert client.patch(url, json=off, headers=bearer(shop.rider)).status_code == 403
    assert client.patch(url, json=off, headers=bearer(shop.other_rider)).json() == off

    empty = board()
    assert (empty["online"], empty["offers"], empty["orders"]) == (True, [], [])
    order_id = shop.order_at("READY")["id"]
    dispatch(uuid.UUID(order_id))
    [offer] = board()["offers"]  # the other rider is not taking orders
    assert offer["order_id"] == order_id
    assert offer["pickup"]["name"].startswith("Test Restaurant")
    assert "address" not in offer["dropoff"]

    accept = f"/api/riders/{shop.rider['id']}/offers/{offer['offer_id']}/accept"
    assert client.post(accept, headers=bearer(shop.rider)).status_code == 200
    after = board()
    assert after["offers"] == []
    assert after["orders"][0]["delivery_address"]["address"]
    for step in ("PICKED_UP", "DELIVERED"):
        assert shop.api.status(shop.rider, order_id, step).status_code == 200
    assert (board()["orders"], board()["delivered_today"]) == ([], 1)
    other = f"/api/riders/{shop.rider['id']}/dashboard"
    assert shop.api.get(other, shop.other_rider).status_code == 403


def test_the_operations_overview(shop: Shop) -> None:
    shop.order_at("DELIVERED")
    ready = shop.order_at("READY")["id"]
    body = shop.api.get("/api/operations/overview", shop.admin).json()
    assert body["active_by_status"] == {"READY": 1}
    assert (body["delivered_24h"], body["cancelled_24h"], body["riders_online"]) == (1, 0, 2)
    assert [order["id"] for order in body["active_orders"]] == [ready]
    assert abs(body["riders"][0]["lat"] - NEAR["lat"]) < 0.02
    assert shop.api.get("/api/operations/overview", shop.customer).status_code == 403


@pytest.fixture
def demo(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(get_settings(), "enable_demo", True)
    with TestClient(create_app()) as client:
        yield client


def test_demo_sign_in(demo: TestClient) -> None:
    with ThreadPoolExecutor(4) as pool:
        first = [r.json() for r in pool.map(lambda _: demo.get("/api/demo"), range(4))]
    assert all(reply == first[0] for reply in first)
    second = first[0]["restaurants"][1]["id"]
    for role in ("CUSTOMER", "RESTAURANT", "RIDER", "ADMIN"):
        extra = {"restaurant_id": second} if role == "RESTAURANT" else {}
        reply = demo.post("/api/demo/session", json={"role": role, **extra}).json()
        me = demo.get("/api/auth/me", headers=bearer({"token": reply["access_token"]})).json()
        assert me["role"] == role
        if role == "RESTAURANT":
            assert me["restaurant_id"] == second
    customer = demo.post("/api/demo/session", json={"role": "CUSTOMER"}).json()
    listed = demo.get("/api/restaurants", headers=bearer({"token": customer["access_token"]}))
    assert len(listed.json()["restaurants"]) == len(first[0]["restaurants"]) == 6
    with transaction() as session:
        assert session.scalar(select(func.count(User.id)).where(User.role == "ADMIN")) == 1


def test_the_demo_is_off_by_default(shop: Shop) -> None:
    assert shop.api.client.get("/api/demo").status_code == 404
    assert shop.api.client.post("/api/demo/session", json={"role": "ADMIN"}).status_code == 404


def test_pages_are_served_without_hiding_errors(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<h1>app</h1>")
    (tmp_path / "assets" / "a.js").write_text("1")
    app = FastAPI()
    mount_web(app, tmp_path)
    client = TestClient(app)
    for path in ("/", "/customer", "/customer/orders/1", "/rider", "/ops", "/demo"):
        assert client.get(path).text == "<h1>app</h1>"
    assert client.get("/assets/a.js").text == "1"
    for path in ("/api/nothing", "/unknown", "/assets/../index.html"):
        assert client.get(path).status_code == 404

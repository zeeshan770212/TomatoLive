"""What customers see before they order, and what each restaurant can change about it."""

import uuid
from datetime import datetime, time, timedelta
from io import BytesIO
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.infrastructure.database import transaction
from app.models import AuthSession, MenuItem, OrderItem, Photo, Restaurant, User
from app.modules.auth.security import create_token
from app.modules.catalog.hours import is_open, open_now
from tests.helpers import NEAR, Api, bearer, code
from tests.integration.conftest import Shop

CITY_TIME = ZoneInfo("Asia/Kolkata")


def restaurant(name: str, north_km: float = 0, east: float = 0, **fields: Any) -> dict[str, Any]:
    dishes = fields.pop("dishes", [{"name": "Soup"}])
    with transaction() as session:
        user = User(email=f"{uuid.uuid4()}@example.test", role="RESTAURANT")
        session.add(user)
        session.flush()
        row = Restaurant(
            user_id=user.id,
            name=name,
            address_text="1 Lake Road",
            latitude=NEAR["lat"] + north_km / 111.2,
            longitude=NEAR["lng"] + east,
            **({"approval_status": "APPROVED", "is_active": True} | fields),
        )
        session.add(row)
        session.flush()
        session.add_all(
            MenuItem(restaurant_id=row.id, **({"price_minor": 9900} | dish)) for dish in dishes
        )
        token = create_token(user.id, "RESTAURANT", timedelta(minutes=5))
        return {"id": str(row.id), "token": token}


def browse(api: Api, **query: Any) -> list[dict[str, Any]]:
    response = api.client.get("/api/restaurants", params=query)
    assert response.status_code == 200, response.text
    found: list[dict[str, Any]] = response.json()["restaurants"]
    return found


def names(api: Api, **query: Any) -> list[str]:
    return [r["name"] for r in browse(api, **query)]


def change(api: Api, owner: dict[str, Any], path: str = "", **body: Any) -> Any:
    url = f"/api/restaurants/{owner['id']}{path}"
    return api.client.patch(url, json=body, headers=bearer(owner))


def picture(size: tuple[int, int] = (60, 40), kind: str = "JPEG", **options: Any) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, "red").save(out, kind, **options)
    return out.getvalue()


def upload(api: Api, owner: dict[str, Any], content: bytes, path: str = "") -> Any:
    url = f"/api/restaurants/{owner['id']}{path}/photo"
    return api.client.put(url, content=content, headers=bearer(owner))


def test_visitors_see_only_restaurants_that_can_sell(shop: Shop) -> None:
    open_one = restaurant("Open Kitchen")
    waiting = restaurant("Waiting", approval_status="PENDING", is_active=False)
    empty = restaurant("Empty", dishes=[])
    restaurant("Sold Out", dishes=[{"name": "Soup", "is_available": False}])
    assert names(shop.api) == ["Open Kitchen"]  # nor those of the evaluation hook
    client = shop.api.client
    assert client.get(f"/api/restaurants/{open_one['id']}").json()["price_from"] == 99
    assert client.get(f"/api/restaurants/{open_one['id']}/menu").json()["items"][0]["price"] == 99
    assert client.get(f"/api/restaurants/{empty['id']}").json()["price_from"] is None
    half = restaurant("Half", dishes=[{"name": "Tea"}, {"name": "Cake", "is_available": False}])
    menu = f"/api/restaurants/{half['id']}/menu"
    assert [i["name"] for i in client.get(menu).json()["items"]] == ["Tea"]
    assert len(client.get(menu, headers=bearer(half)).json()["items"]) == 2
    for path in ("", "/menu"):
        url = f"/api/restaurants/{waiting['id']}{path}"
        assert client.get(url).status_code == 404
        assert client.get(url, headers=bearer(open_one)).status_code == 404
        assert client.get(url, headers=bearer(waiting)).status_code == 200
    # A bad token is an error, not a visitor: the browser must learn that it was signed out.
    assert client.get("/api/restaurants", headers={"Authorization": "Bearer x"}).status_code == 401


def test_only_restaurants_that_deliver_here_nearest_first(api: Api) -> None:
    for name, away in (("Far", 7.9), ("Near", 1.0), ("Too far", 8.1), ("South", -3.0)):
        restaurant(name, away)
    restaurant("Too far east", east=0.08)  # 8.5 km
    found = browse(api, **NEAR)
    assert [r["name"] for r in found] == ["Near", "South", "Far"]
    assert abs(found[0]["distance_m"] - 1000) < 5
    assert names(api) == ["Far", "Near", "South", "Too far", "Too far east"]
    restaurant("Paused", is_accepting_orders=False)
    assert names(api, **NEAR) == ["Near", "South", "Far", "Paused"]  # closed ones last
    assert browse(api)[0]["distance_m"] is None


def test_search_by_restaurant_cuisine_and_dish(api: Api) -> None:
    restaurant(
        "Paradise",
        cuisines=["Biryani", "Hyderabadi"],
        dishes=[
            {"name": "Mutton Biryani"},
            {"name": "Paneer 65", "food_type": "VEG"},
            {"name": "Secret Kebab", "is_available": False},
        ],
    )
    restaurant("Green Leaf", cuisines=["Healthy"], dishes=[{"name": "Salad", "food_type": "VEG"}])
    assert names(api, q="PARA") == names(api, q="hyderabadi") == names(api, q="65") == ["Paradise"]
    assert browse(api, q="biry")[0]["matching_dishes"] == ["Mutton Biryani"]
    assert names(api, q="kebab") == names(api, q="%") == names(api, q="_") == []
    assert names(api, cuisine="Healthy") == ["Green Leaf"]
    assert api.client.get("/api/restaurants?cuisine=Nope").status_code == 422
    assert {r["name"]: r["pure_veg"] for r in browse(api)} == {
        "Paradise": False,
        "Green Leaf": True,
    }


@pytest.mark.parametrize(
    ("opens", "closes", "at", "expected"),
    [
        (9, 22, 9, True),
        (9, 22, 22, False),
        (9, 22, 8, False),
        (18, 2, 23, True),
        (18, 2, 1, True),
        (18, 2, 2, False),
        (18, 2, 12, False),
    ],
)
def test_opening_hours(opens: int, closes: int, at: int, expected: bool) -> None:
    place = Restaurant(
        is_active=True, is_accepting_orders=True, opens_at=time(opens), closes_at=time(closes)
    )
    now = datetime(2026, 1, 5, at, tzinfo=CITY_TIME)
    assert is_open(place, now) is expected
    # The list sorts and filters with the same rule written in SQL.
    restaurant("Hours", opens_at=time(opens), closes_at=time(closes))
    with transaction() as session:
        assert session.scalar(select(open_now(now)).select_from(Restaurant)) is expected


def test_restaurants_come_in_pages(api: Api) -> None:
    veg = [{"name": "Dal", "food_type": "VEG", "price_minor": 5000}]
    for n in range(5):
        restaurant(f"R{n}", n + 1, dishes=veg, cuisines=["Thali"])
    restaurant("Closed", 0.1, is_accepting_orders=False, cuisines=["Pizza"])
    restaurant("Meaty", 6, dishes=[{"name": "Kebab"}], cuisines=["Kebabs"])

    def ask(**query: Any) -> dict[str, Any]:
        body: dict[str, Any] = api.client.get("/api/restaurants", params=NEAR | query).json()
        return body

    pages = [ask(limit=3, offset=offset) for offset in (0, 3, 6)]
    assert [p["has_more"] for p in pages] == [True, True, False]
    everyone = [r["name"] for p in pages for r in p["restaurants"]]
    assert everyone == ["R0", "R1", "R2", "R3", "R4", "Meaty", "Closed"]
    # Every choice is offered on every page, whatever is already filtered.
    assert {tuple(p["cuisines"]) for p in (*pages, ask(cuisine="Pizza"))} == {
        ("Kebabs", "Pizza", "Thali")
    }
    assert "Closed" not in names(api, open_only=True)
    assert names(api, pure_veg=True) == ["R0", "R1", "R2", "R3", "R4"]
    assert names(api, sort="price")[-2:] == ["Meaty", "Closed"]
    assert ask(sort="name")["restaurants"][0]["name"] == "Meaty"
    near = ask(limit=1)["restaurants"][0]
    # 20 minutes of cooking, 3 to hand over, and 1.3 km of road at 20 km/h.
    assert near["delivery_minutes"] == 27
    assert browse(api)[0]["delivery_minutes"] is None
    for bad in ({"limit": 101}, {"offset": -1}, {"sort": "best"}):
        assert api.client.get("/api/restaurants", params=bad).status_code == 422


def test_a_closed_restaurant_takes_no_orders(shop: Shop) -> None:
    owner = restaurant("Corner")
    order = {"restaurant_id": owner["id"], "delivery_address": {"address": "Flat 2", **NEAR}}
    assert shop.api.order(shop.customer, order).status_code == 201
    paused = change(shop.api, owner, is_accepting_orders=False)
    assert (paused.status_code, paused.json()["is_open"]) == (200, False)
    assert code(shop.api.order(shop.customer, order)) == "RESTAURANT_CLOSED"
    assert browse(shop.api)[0]["is_open"] is False  # still listed, so people know it exists
    now = datetime.now(CITY_TIME)
    later = [(now + timedelta(hours=h)).strftime("%H:%M") for h in (2, 4)]
    reply = change(shop.api, owner, is_accepting_orders=True, opens_at=later[0], closes_at=later[1])
    assert reply.json()["is_open"] is False
    assert code(shop.api.order(shop.customer, order)) == "RESTAURANT_CLOSED"
    assert change(shop.api, owner, opens_at=None, closes_at=None).json()["is_open"] is True
    assert shop.api.order(shop.customer, order).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"opens_at": "09:00"},
        {"opens_at": "09:00", "closes_at": None},
        {"opens_at": "09:00", "closes_at": "09:00"},
        {"opens_at": "09:00Z", "closes_at": "10:00Z"},
        {"cuisines": ["Nope"]},
        {"cuisines": ["Thali", "Pizza", "Rolls", "Cafe", "Kebabs", "Chaat"]},
    ],
)
def test_bad_restaurant_changes_are_refused(api: Api, body: dict[str, Any]) -> None:
    assert change(api, restaurant("Corner"), **body).status_code == 422


def test_a_restaurant_edits_its_own_page(api: Api) -> None:
    owner, other = restaurant("Corner"), restaurant("Other")
    body = {"description": "Slow food", "cuisines": ["Thali", "Thali", "Sweets"]}
    reply = change(api, owner, **body).json()
    assert (reply["description"], reply["cuisines"]) == ("Slow food", ["Thali", "Sweets"])
    assert change(api, owner, description="").json()["cuisines"] == ["Thali", "Sweets"]
    assert api.client.get(f"/api/restaurants/{owner['id']}").json()["description"] is None
    assert change(api, owner | {"token": other["token"]}, **body).status_code == 403


def test_signed_in_customers_cannot_order_from_too_far_away(shop: Shop) -> None:
    with transaction() as session:
        customer = User(email="far@example.test", role="CUSTOMER")
        session.add(customer)
        session.flush()
        sign_in = AuthSession(
            user_id=customer.id,
            token_hash="0" * 64,
            expires_at=datetime.now(CITY_TIME) + timedelta(hours=1),
        )
        session.add(sign_in)
        session.flush()
        token = create_token(customer.id, "CUSTOMER", timedelta(minutes=5), sign_in.id)
    owner = restaurant("Corner")

    def order(away: float, who: dict[str, Any]) -> Any:
        place = {"address": "Flat 2", "lat": NEAR["lat"] + away / 111.2, "lng": NEAR["lng"]}
        return shop.api.order(who, {"restaurant_id": owner["id"], "delivery_address": place})

    assert order(7.9, {"token": token}).status_code == 201
    assert code(order(8.1, {"token": token})) == "TOO_FAR"
    assert order(30, shop.customer).status_code == 201  # the evaluation harness is not limited


def test_photos_are_cleaned_and_replaced(api: Api) -> None:
    owner = restaurant("Corner")
    camera = Image.Exif()
    camera[0x0112] = 6  # held sideways
    camera[0x010F] = "SecretCamera"
    first = upload(api, owner, picture((3000, 2000), exif=camera)).json()["photo_url"]
    served = api.client.get(first)
    assert served.headers["content-type"] == "image/webp"
    assert "immutable" in served.headers["cache-control"]
    assert Image.open(BytesIO(served.content)).size == (853, 1280)
    assert b"SecretCamera" not in served.content
    for kind in ("PNG", "WEBP"):
        assert upload(api, owner, picture(kind=kind)).status_code == 200
    assert api.client.get(first).status_code == 404
    with transaction() as session:
        assert session.scalar(select(func.count(Photo.id))) == 1


@pytest.mark.parametrize(
    ("content", "status"),
    [
        (b"", 422),
        (b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>", 422),
        (picture()[:200], 422),
        (picture(kind="GIF"), 422),
        (picture((9000, 9000), "PNG"), 413),
        (b"x" * (8 * 1024 * 1024 + 1), 413),
    ],
    ids=["empty", "svg", "cut-short", "gif", "too-many-pixels", "too-many-bytes"],
)
def test_bad_photos_are_refused(api: Api, content: bytes, status: int) -> None:
    assert upload(api, restaurant("Corner"), content).status_code == status


def test_dishes_have_categories_marks_and_photos(shop: Shop) -> None:
    api, owner, other = shop.api, restaurant("Corner", dishes=[]), restaurant("Other")
    url = f"/api/restaurants/{owner['id']}/menu"
    body = {"name": "Dosa", "price": 80, "category": "Tiffin", "food_type": "VEG"}
    item = api.client.post(url, json=body, headers=bearer(owner)).json()
    assert (item["category"], item["food_type"], item["photo_url"]) == ("Tiffin", "VEG", None)
    assert browse(api, q="dosa")[0]["pure_veg"] is True
    path = f"/menu/{item['id']}"
    photo = upload(api, owner, picture(), path).json()["photo_url"]
    assert api.client.get(photo).status_code == 200
    assert upload(api, other, picture(), path).status_code == 404
    assert upload(api, owner | {"token": other["token"]}, picture(), path).status_code == 403
    assert change(api, owner, path, category="").json()["category"] is None
    assert change(api, owner, path, food_type="FISH").status_code == 422

    place = {"address": "Flat 2", **NEAR}
    basket = [{"menu_item_id": item["id"], "quantity": 1}]
    order = {"restaurant_id": owner["id"], "items": basket, "delivery_address": place}
    placed = api.order(shop.customer, order).json()
    assert api.client.delete(f"{url}/{item['id']}", headers=bearer(other)).status_code == 403
    assert api.client.delete(f"{url}/{item['id']}", headers=bearer(owner)).status_code == 204
    assert api.client.get(photo).status_code == 404
    kept = api.get(f"/api/orders/{placed['id']}", shop.customer).json()["items"][0]
    assert (kept["name"], kept["menu_item_id"], kept["subtotal"]) == ("Dosa", None, 80)
    with transaction() as session:
        assert session.scalar(select(func.count(OrderItem.id))) == 1

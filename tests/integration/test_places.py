"""Searching for real addresses."""

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.config import get_settings
from app.infrastructure.redis import get_redis
from app.modules.places import search
from tests.helpers import Api, code

HERE = "lat=17.3851&lng=78.4867"


def spot(lng: float = 78.4746, lat: float = 17.3616, **about: Any) -> dict[str, Any]:
    about = {"countrycode": "IN", "type": "house", "city": "Hyderabad", **about}
    return {"geometry": {"coordinates": [lng, lat]}, "properties": about}


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[httpx.URL]]:
    def install(*features: dict[str, Any], reply: Any = None) -> list[httpx.URL]:
        asked: list[httpx.URL] = []

        def handle(request: httpx.Request) -> httpx.Response:
            asked.append(request.url)
            found: httpx.Response = (
                reply(request) if reply else httpx.Response(200, json={"features": features})
            )
            return found

        client = httpx.Client(transport=httpx.MockTransport(handle))
        monkeypatch.setattr(search, "get_client", lambda: client)
        return asked

    monkeypatch.setattr(get_settings(), "geocoding_url", "https://places.test/")
    monkeypatch.setattr(search, "_paused_until", 0.0)
    return install


def places(api: Api, path: str) -> list[dict[str, Any]]:
    reply = api.client.get(f"/api/places{path}")
    assert reply.status_code == 200, reply.text
    found: list[dict[str, Any]] = reply.json()["places"]
    return found


def test_search_gives_readable_addresses_in_india(api: Api, server: Any) -> None:
    charminar = spot(
        name="Charminar", street="Char Kaman", district="Ward 49 Ghansi Bazar", postcode="500002"
    )
    asked = server(
        charminar,
        charminar,
        spot(housenumber="12", street="Road No 3", locality="Abids"),
        spot(name="Charminar", countrycode="PK"),
        spot(name="Telangana", type="state"),
        spot(city=None),
    )
    assert places(api, f"?q=%20Charminar&{HERE}") == [
        {
            "name": "Charminar",
            "address": "Char Kaman, Ghansi Bazar, Hyderabad 500002",
            "lat": 17.3616,
            "lng": 78.4746,
        },
        {"name": "12 Road No 3", "address": "Abids, Hyderabad", "lat": 17.3616, "lng": 78.4746},
    ]
    sent = dict(asked[0].params)
    assert (asked[0].path, sent["q"]) == ("/api", "Charminar")
    assert (sent["lat"], sent["lon"]) == ("17.4", "78.5")  # roughly where, not exactly


def test_answers_are_kept_without_the_words_or_the_place(api: Api, server: Any) -> None:
    asked = server(spot(name="Charminar"))
    first = places(api, f"?q=charminar&{HERE}")
    assert places(api, f"?q=Charminar&{HERE}") == first
    assert len(asked) == 1
    places(api, f"?q=golconda&{HERE}")
    assert len(asked) == 2
    keys = [str(key) for key in get_redis().scan_iter("place:*")]
    assert len(keys) == 2
    assert not any("charminar" in key or "17.4" in key for key in keys)


def test_a_point_is_named_after_its_street_not_the_shop_there(api: Api, server: Any) -> None:
    asked = server(spot(name="Bright Dental", housenumber="7", street="Abids Road"))
    assert places(api, f"/at?{HERE}") == [
        {"name": "Abids Road", "address": "Hyderabad", "lat": 17.3851, "lng": 78.4867}
    ]
    assert (asked[0].path, asked[0].params["lat"]) == ("/reverse", "17.3851")


def test_a_point_nobody_knows_is_no_error(api: Api, server: Any) -> None:
    server()
    assert places(api, f"/at?{HERE}") == []


@pytest.mark.parametrize(
    "reply",
    [
        lambda _: httpx.Response(503),
        lambda _: httpx.Response(200, text="<html>"),
        lambda _: httpx.Response(200, json={"features": [{"properties": {}}]}),
        lambda _: httpx.Response(200, json=[]),
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)),
    ],
)
def test_a_broken_search_server_says_so_and_rests(api: Api, server: Any, reply: Any) -> None:
    asked = server(reply=reply)
    for _ in range(3):
        answer = api.client.get(f"/api/places?q=charminar&{HERE}")
        assert (answer.status_code, code(answer)) == (503, "PLACES_UNAVAILABLE")
    assert len(asked) == 1


def test_words_it_cannot_read_find_nothing(api: Api, server: Any) -> None:
    asked = server(reply=lambda _: httpx.Response(400))
    assert places(api, f"?q=%3F%3F%3F&{HERE}") == []
    assert places(api, f"?q=!!!&{HERE}") == []
    assert len(asked) == 2


def test_without_a_search_server_it_is_off(api: Api) -> None:
    assert api.client.get(f"/api/places?q=charminar&{HERE}").status_code == 503


@pytest.mark.parametrize("query", ["?q=ab", "?q=%20%20%20%20", "?q=abc&lat=95", "/at?lat=17"])
def test_bad_searches_never_reach_the_server(api: Api, server: Any, query: str) -> None:
    asked = server(spot(name="x"))
    path = query if "lat" in query else f"{query}&{HERE}"
    assert api.client.get(f"/api/places{path}").status_code in (400, 422)
    assert asked == []


def test_searches_are_limited(api: Api, server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    server(spot(name="x"))
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(get_settings(), "rate_limit_places_per_minute", 3)
    codes = [api.client.get(f"/api/places?q=abc&{HERE}").status_code for _ in range(5)]
    # A new minute may begin in between.
    assert codes[:3] == [200] * 3
    assert 429 in codes

import math

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select

from app.config import get_settings
from app.infrastructure.database import transaction
from app.infrastructure.redis import RIDERS_GEO, RIDERS_LAST_SEEN, get_redis, rider_location_key
from app.main import create_app
from app.models import Restaurant, Rider, User
from app.modules.evaluation import router as evaluation
from tests.helpers import NEAR, Api, code

REQUEST = {"riders": 1, "restaurants": 1, "customers": 1, "near": NEAR, "rider_capacity": 2}


def test_response_has_exactly_the_contract_fields(api: Api) -> None:
    response = api.client.post(
        "/api/eval/actors", json=REQUEST | {"riders": 100, "restaurants": 10, "customers": 50}
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"riders", "restaurants", "customers"}
    assert [len(body[k]) for k in ("riders", "restaurants", "customers")] == [100, 10, 50]
    assert all(set(r) == {"id", "token", "capacity"} for r in body["riders"])
    assert all(set(a) == {"id", "token"} for a in body["restaurants"] + body["customers"])
    assert {r["capacity"] for r in body["riders"]} == {2}


def test_riders_are_online_and_near(api: Api) -> None:
    riders = {r["id"] for r in api.actors(riders=30)["riders"]}
    redis = get_redis()
    nearby = redis.geosearch(
        RIDERS_GEO, longitude=NEAR["lng"], latitude=NEAR["lat"], radius=1510, unit="m"
    )
    assert set(nearby) == riders
    seconds, _ = redis.time()
    for rider_id in riders:
        seen = redis.zscore(RIDERS_LAST_SEEN, rider_id)
        assert seen is not None and abs(seconds * 1000 - seen) < 5000
        assert set(redis.hgetall(rider_location_key(rider_id))) == {"lat", "lng", "received_at_ms"}
        assert 0 < redis.ttl(rider_location_key(rider_id)) <= 300
    with transaction() as session:
        assert set(session.scalars(select(Rider.active_order_count))) == {0}
        place = session.scalars(select(Restaurant)).one()
    assert math.dist((place.latitude, place.longitude), (NEAR["lat"], NEAR["lng"])) < 0.02


@pytest.mark.parametrize("empty", ["riders", "restaurants", "customers"])
def test_zero_of_a_kind_is_allowed(api: Api, empty: str) -> None:
    response = api.client.post("/api/eval/actors", json=REQUEST | {empty: 0})
    assert response.status_code == 200
    assert response.json()[empty] == []


@pytest.mark.parametrize(
    "bad",
    [
        {"riders": 501},
        {"riders": -1},
        {"riders": "5"},
        {"rider_capacity": 0},
        {"near": {"lat": 91, "lng": 0}},
        {"near": {"lat": 0}},
    ],
)
def test_bad_requests_create_nothing(api: Api, bad: dict[str, object]) -> None:
    response = api.client.post("/api/eval/actors", json=REQUEST | bad)
    assert (response.status_code, code(response)) == (422, "VALIDATION_ERROR")
    with transaction() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 0


def test_place_and_capacity_have_defaults(api: Api) -> None:
    body = {"riders": 1, "restaurants": 1, "customers": 1}
    response = api.client.post("/api/eval/actors", json=body)
    assert response.status_code == 200
    assert response.json()["riders"][0]["capacity"] == 2


def test_redis_failure_creates_nothing(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(_: object) -> None:
        raise RedisConnectionError

    monkeypatch.setattr(evaluation, "mark_online", down)
    response = api.client.post("/api/eval/actors", json=REQUEST)
    assert (response.status_code, code(response)) == (503, "DEPENDENCY_UNAVAILABLE")
    with transaction() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 0


def test_absent_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "enable_eval_endpoints", False)
    client = TestClient(create_app())
    response = client.post("/api/eval/actors", json=REQUEST)
    assert (response.status_code, code(response)) == (404, "NOT_FOUND")
    assert "/api/eval/actors" not in client.get("/openapi.json").json()["paths"]

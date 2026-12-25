import pytest

from app.modules.tracking.eta import Point, distance_km, estimate

RESTAURANT = Point(17.385, 78.4867)
CUSTOMER = Point(17.405, 78.4867)


def test_known_distances() -> None:
    assert distance_km(Point(0, 0), Point(0, 1)) == pytest.approx(111.19, abs=0.01)
    # Hyderabad to Bengaluru is about 500 km in a straight line.
    assert distance_km(RESTAURANT, Point(12.9716, 77.5946)) == pytest.approx(500, abs=5)
    assert distance_km(Point(90, 0), Point(-90, 0)) == pytest.approx(20015, abs=1)
    assert distance_km(RESTAURANT, RESTAURANT) == 0


def test_after_pickup_only_the_last_leg_counts() -> None:
    # 2.22 km x 1.3 at 20 km/h is 8.67 minutes.
    eta = estimate(RESTAURANT, RESTAURANT, CUSTOMER, picked_up=True)
    assert (eta.seconds, eta.minutes, eta.phase) == (520, 9, "TO_CUSTOMER")


def test_before_pickup_adds_the_restaurant_leg_and_handling() -> None:
    rider = Point(17.375, 78.4867)  # half as far again, on the other side
    eta = estimate(rider, RESTAURANT, CUSTOMER, picked_up=False)
    assert eta.seconds == pytest.approx(520 * 1.5 + 180, abs=2)
    assert eta.phase == "TO_PICKUP"


def test_eta_falls_as_the_rider_approaches() -> None:
    etas = [
        estimate(Point(17.385 + n * 0.002, 78.4867), RESTAURANT, CUSTOMER, picked_up=True).seconds
        for n in range(11)
    ]
    assert etas == sorted(etas, reverse=True)
    assert len(set(etas)) == 11


def test_bounds() -> None:
    arrived = estimate(CUSTOMER, RESTAURANT, CUSTOMER, picked_up=True)
    assert (arrived.seconds, arrived.minutes) == (0, 1)
    far = estimate(Point(-33.9, 151.2), RESTAURANT, CUSTOMER, picked_up=False)
    assert (far.seconds, far.minutes) == (180 * 60, 180)

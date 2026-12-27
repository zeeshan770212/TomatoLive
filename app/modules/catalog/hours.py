"""When a restaurant takes orders."""

from datetime import datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, and_, case, or_

from app.models import Restaurant

CITY_TIME = ZoneInfo("Asia/Kolkata")  # one city, so one time zone


def is_open(restaurant: Restaurant, now: datetime | None = None) -> bool:
    """No hours means always. Closing before opening means past midnight."""
    if not (restaurant.is_active and restaurant.is_accepting_orders):
        return False
    opens, closes = restaurant.opens_at, restaurant.closes_at
    if opens is None or closes is None:
        return True
    at: time = (now or datetime.now(CITY_TIME)).astimezone(CITY_TIME).time()
    return opens <= at < closes if opens < closes else at >= opens or at < closes


def open_now(now: datetime | None = None) -> ColumnElement[bool]:
    """`is_open` as SQL, so that a page of restaurants can be sorted and filtered by it."""
    at = (now or datetime.now(CITY_TIME)).astimezone(CITY_TIME).time()
    opens, closes = Restaurant.opens_at, Restaurant.closes_at
    return and_(
        Restaurant.is_active,
        Restaurant.is_accepting_orders,
        case(
            (opens.is_(None), True),
            (opens < closes, and_(opens <= at, closes > at)),
            else_=or_(opens <= at, closes > at),
        ),
    )

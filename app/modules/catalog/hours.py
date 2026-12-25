"""When a restaurant takes orders."""

from datetime import datetime, time
from zoneinfo import ZoneInfo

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

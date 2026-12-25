"""What an order costs. Whole paise only, and no database, so every rule is easy to test."""

import math
from dataclasses import dataclass

from app.config import Settings

SMALLEST_FOOD_CHARGE = 100  # a coupon never makes the food itself free: at least ₹1 is paid


@dataclass(frozen=True)
class Offer:
    """The part of a coupon that changes the bill."""

    kind: str
    value: int
    max_discount_minor: int | None = None


@dataclass(frozen=True)
class Bill:
    subtotal: int
    delivery_fee: int
    discount: int
    tax: int

    @property
    def total(self) -> int:
        return self.subtotal + self.delivery_fee - self.discount + self.tax


def delivery_fee(metres: float, settings: Settings) -> int:
    """A base fee, then a charge for each kilometre started beyond the included distance."""
    beyond = max(0.0, metres - settings.delivery_fee_included_m)
    return (
        settings.delivery_fee_base_minor
        + math.ceil(beyond / 1000) * settings.delivery_fee_per_km_minor
    )


def make_bill(subtotal: int, fee: int, offer: Offer | None, settings: Settings) -> Bill:
    """Tax is charged on what is left after the discount, at each part's own rate."""
    off_food = off_fee = 0
    if offer is not None:
        if offer.kind == "FREE_DELIVERY":
            off_fee = fee
        else:
            wanted = subtotal * offer.value // 100 if offer.kind == "PERCENT" else offer.value
            if offer.max_discount_minor is not None:
                wanted = min(wanted, offer.max_discount_minor)
            off_food = min(wanted, max(0, subtotal - SMALLEST_FOOD_CHARGE))
    tax = _percent(subtotal - off_food, settings.food_tax_percent) + _percent(
        fee - off_fee, settings.delivery_tax_percent
    )
    return Bill(subtotal, fee, off_food + off_fee, tax)


def _percent(amount: int, percent: int) -> int:
    return (amount * percent + 50) // 100  # half a paisa rounds up

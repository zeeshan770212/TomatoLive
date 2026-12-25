"""Worked examples, so a change to the arithmetic has to be deliberate."""

import pytest

from app.config import get_settings
from app.modules.pricing.bill import Offer, delivery_fee, make_bill


@pytest.mark.parametrize(
    ("metres", "fee"), [(0, 2500), (2000, 2500), (2001, 3300), (3000, 3300), (3001, 4100)]
)
def test_delivery_fee_grows_by_the_kilometre(metres: float, fee: int) -> None:
    assert delivery_fee(metres, get_settings()) == fee


@pytest.mark.parametrize(
    ("offer", "discount", "tax"),
    [
        (None, 0, 2500 + 450),  # 5% of ₹500 and 18% of ₹25
        (Offer("PERCENT", 20), 10000, 2000 + 450),
        (Offer("PERCENT", 20, 7500), 7500, 2125 + 450),
        (Offer("FLAT", 5000), 5000, 2250 + 450),
        (Offer("FLAT", 90000), 49900, 5 + 450),  # ₹1 of food is always paid for
        (Offer("FREE_DELIVERY", 0), 2500, 2500),
    ],
)
def test_tax_follows_the_discount(offer: Offer | None, discount: int, tax: int) -> None:
    bill = make_bill(50000, 2500, offer, get_settings())
    assert (bill.discount, bill.tax) == (discount, tax)
    assert bill.total == 50000 + 2500 - discount + tax


def test_paise_are_never_split() -> None:
    settings = get_settings()
    assert make_bill(9990, 0, None, settings).tax == 500  # 499.5 rounds up
    assert make_bill(9989, 0, None, settings).tax == 499
    assert make_bill(9999, 0, Offer("PERCENT", 33), settings).discount == 3299  # rounds down
    assert make_bill(50, 0, Offer("FLAT", 100), settings).discount == 0

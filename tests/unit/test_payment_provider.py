import time
from decimal import Decimal

import pytest
from fastapi.exceptions import RequestValidationError

from app.errors import AppError
from app.modules.payments.provider import sign, to_minor, verify_signature
from app.modules.payments.schemas import parse_event
from tests.helpers import SECRET, signature

BODY = b'{"id":"evt_1"}'


def test_known_signature_vector() -> None:
    # printf '1790000000.{"id":"evt_1"}' | openssl dgst -sha256 -hmac whsec_aiopen_r2_test
    assert (
        sign(SECRET, "1790000000", BODY)
        == "fc308f0efb71bf7c420ec96fc27e7c543ca7430bae5fca4270198bd5fffc4853"
    )


def test_valid_signature_returns_its_timestamp() -> None:
    now = int(time.time())
    header = signature(BODY, now)
    assert verify_signature(header, BODY, SECRET, 300) == now
    assert verify_signature(header.replace(",", ", "), BODY, SECRET, 300) == now


@pytest.mark.parametrize("offset", [-301, 301])
def test_old_and_future_timestamps_are_rejected(offset: int) -> None:
    header = signature(BODY, int(time.time()) + offset + (1 if offset > 0 else 0))
    with pytest.raises(AppError) as error:
        verify_signature(header, BODY, SECRET, 300)
    assert error.value.code == "WEBHOOK_TIMESTAMP_INVALID"


def test_forgeries_are_rejected() -> None:
    good = signature(BODY)
    t, v1 = good.split(",")
    later = f"t={int(t[2:]) + 1}"
    for header, body in [
        (None, BODY),
        ("", BODY),
        ("garbage", BODY),
        (t, BODY),
        (v1, BODY),
        (f"{t},v1=", BODY),
        (f"{t},v1={'0' * 64}", BODY),
        (f"{t},v1={'é' * 64}", BODY),
        (f"{later},{v1}", BODY),  # the timestamp is part of what is signed
        (f"{good},{v1}", BODY),
        (f"t=-5,{v1}", BODY),
        (f"t=١٢٣,{v1}", BODY),
        (good, BODY + b" "),
        (signature(BODY, secret="wrong"), BODY),
    ]:
        with pytest.raises(AppError) as error:
            verify_signature(header, body, SECRET, 300)
        assert error.value.status == 401, header


@pytest.mark.parametrize(
    ("amount", "minor"), [("500", 50000), ("0.29", 29), ("1.10", 110), ("9999999.99", 999999999)]
)
def test_amounts_convert_exactly(amount: str, minor: int) -> None:
    body = f'{{"id":"e","type":"payment.succeeded","data":{{"order_id":"{"0" * 32}","amount":'
    event = parse_event(f"{body}{amount}}}}}".encode())
    assert to_minor(event.data.amount) == minor
    assert to_minor(Decimal(amount)) == minor


@pytest.mark.parametrize(
    "amount", ["-1", "1.001", "NaN", "Infinity", "true", "null", "1e400", "{}"]
)
def test_bad_amounts_are_rejected(amount: str) -> None:
    body = f'{{"id":"e","type":"payment.succeeded","data":{{"order_id":"{"0" * 32}","amount":'
    with pytest.raises(RequestValidationError):
        parse_event(f"{body}{amount}}}}}".encode())


@pytest.mark.parametrize("body", [b"", b"{", b"[]", b"\xff", b"null", b"[" * 100_000])
def test_malformed_bodies_are_rejected(body: bytes) -> None:
    with pytest.raises(RequestValidationError):
        parse_event(body)

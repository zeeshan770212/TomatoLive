"""Document 11: separate ways in for customers, restaurants, riders, and staff."""

import re
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.config import get_settings
from app.infrastructure import limits
from app.infrastructure.database import transaction
from app.main import create_app
from app.models import AuditEntry, AuthCode, AuthSession, Restaurant, Rider, User
from app.modules.auth import sessions, two_step
from app.modules.auth.cleanup import remove_stale
from app.modules.auth.security import create_token, create_two_step_token, hash_password
from tests.helpers import NEAR, Api, bearer, code
from tests.integration.conftest import Shop

Inbox = list[tuple[str, str, str]]
PASSWORD = "a-long-password"
NOBODY = "00000000-0000-4000-8000-000000000000"
KITCHEN = {
    "name": "Corner Cafe",
    "address": "1 Lake Road",
    **NEAR,
    "licence_number": "1362 0011 000123",
    "tax_number": "36aabcu9603r1zm",
}
SCOOTER = {
    "vehicle_type": "SCOOTER",
    "vehicle_number": "ts 09 ab 1234",
    "licence_number": "TS09 2015 0001234",
}


def post(api: Api, path: str, body: Any = None, actor: Any = None) -> Response:
    headers = bearer(actor) if actor else {}
    return api.client.post(f"/api{path}", json=body or {}, headers=headers)


def last_code(inbox: Inbox) -> str:
    match = re.search(r"\b\d{6}\b", inbox[-1][1])
    assert match, inbox[-1]
    return match.group()


def actor(response: Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return {"token": response.json()["access_token"], "id": response.json()["user"]["id"]}


def customer(api: Api, inbox: Inbox, email: str = "asha@example.test") -> dict[str, Any]:
    sent = post(api, "/auth/customer/code", {"email": email})
    assert sent.status_code == 202, sent.text
    body = {"request_id": sent.json()["request_id"], "code": last_code(inbox)}
    return actor(post(api, "/auth/customer/verify", body))


def registration(email: str = "owner@example.test", **extra: Any) -> dict[str, Any]:
    person = {"name": "Meera Iyer", "phone": "98765 43210", "password": PASSWORD}
    return person | {"email": email} | extra


def partner(api: Api, inbox: Inbox, door: str, email: str = "owner@example.test") -> dict[str, Any]:
    sent = post(api, f"/auth/{door}/register", registration(email))
    assert sent.status_code == 202, sent.text
    body = {"request_id": sent.json()["request_id"], "code": last_code(inbox)}
    return actor(post(api, f"/auth/{door}/confirm", body))


def login(api: Api, door: str, email: str = "owner@example.test", password: str = PASSWORD) -> Any:
    return post(api, f"/auth/{door}/login", {"email": email, "password": password})


def me(api: Api, who: dict[str, Any]) -> Any:
    return api.get("/api/auth/me", who)


def staff(level: str) -> dict[str, Any]:
    with transaction() as session:
        user = User(email=f"{level.lower()}@example.test", role="ADMIN", staff_role=level)
        session.add(user)
        session.flush()
        return {"id": str(user.id), "token": create_token(user.id, "ADMIN", timedelta(minutes=5))}


def apply(api: Api, door: str, who: dict[str, Any], body: Any) -> Response:
    return api.client.put(f"/api/{door}/application", json=body, headers=bearer(who))


def review(
    api: Api, who: dict[str, Any], kind: str, id: str, decision: str, note: Any = "x"
) -> Any:
    body = {"decision": decision, "note": note}
    return post(api, f"/staff/applications/{kind}/{id}", body, who)


@pytest.fixture
def limited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(limits, "_paused_until", 0.0)


# --- Customers


def test_a_customer_signs_up_and_returns_with_codes(api: Api, inbox: Inbox) -> None:
    first = customer(api, inbox, " Asha@Example.test ")
    assert inbox[-1][0] == "asha@example.test"
    assert me(api, first).json()["role"] == "CUSTOMER"
    again = customer(api, inbox)
    assert again["id"] == first["id"]
    assert me(api, first).status_code == 200  # several devices are fine
    assert len(api.get("/api/auth/sessions", again).json()["sessions"]) == 2


def test_a_code_works_once_and_only_as_sent(api: Api, inbox: Inbox) -> None:
    sent = post(api, "/auth/customer/code", {"email": "a@example.test"}).json()["request_id"]
    right = last_code(inbox)
    wrong = f"{(int(right) + 1) % 1_000_000:06}"
    url = "/auth/customer/verify"
    other = {"request_id": str(uuid.uuid4()), "code": right}
    assert code(post(api, url, other)) == "CODE_INVALID"
    assert code(post(api, url, {"request_id": sent, "code": wrong})) == "CODE_INVALID"
    # The code was for the customer door, not for confirming a rider.
    body = {"request_id": sent, "code": right}
    assert code(post(api, "/auth/rider/confirm", body)) == "CODE_INVALID"
    assert post(api, url, body).status_code == 200
    assert code(post(api, url, body)) == "CODE_INVALID"


def test_guessing_ends_after_five_tries(api: Api, inbox: Inbox) -> None:
    sent = post(api, "/auth/customer/code", {"email": "a@example.test"}).json()["request_id"]
    right = last_code(inbox)
    for step in range(1, 6):
        guess = f"{(int(right) + step) % 1_000_000:06}"
        body = {"request_id": sent, "code": guess}
        assert post(api, "/auth/customer/verify", body).status_code == 400
    body = {"request_id": sent, "code": right}
    assert post(api, "/auth/customer/verify", body).status_code == 400


def test_a_code_expires(api: Api, inbox: Inbox) -> None:
    sent = post(api, "/auth/customer/code", {"email": "a@example.test"}).json()["request_id"]
    with transaction() as session:
        session.execute(update(AuthCode).values(expires_at=func.now()))
    body = {"request_id": sent, "code": last_code(inbox)}
    assert post(api, "/auth/customer/verify", body).status_code == 400


def test_one_code_used_twice_at_once_opens_one_session(api: Api, inbox: Inbox) -> None:
    sent = post(api, "/auth/customer/code", {"email": "a@example.test"}).json()["request_id"]
    body = {"request_id": sent, "code": last_code(inbox)}
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: post(api, "/auth/customer/verify", body), range(4)))
    assert sorted(r.status_code for r in replies) == [200, 400, 400, 400]


def test_codes_are_not_stored_readably(api: Api, inbox: Inbox) -> None:
    post(api, "/auth/rider/register", registration())
    with transaction() as session:
        row = session.scalars(select(AuthCode)).one()
    assert last_code(inbox) not in row.code_hash
    assert PASSWORD not in str(row.details)
    assert row.details["password_hash"].startswith("$argon2id$")


@pytest.mark.parametrize("email", ["nope", "a\x00@example.test", "a@x.test,b@x.test", "a@b@c.test"])
def test_bad_emails_are_refused(api: Api, email: str) -> None:
    assert post(api, "/auth/customer/code", {"email": email}).status_code == 422


def test_addresses_belong_to_one_customer(api: Api, inbox: Inbox) -> None:
    mine, other = customer(api, inbox), customer(api, inbox, "ravi@example.test")
    home = {"label": "Home", "address": "Flat 2", **NEAR}
    added = post(api, "/customer/addresses", home, mine)
    assert added.status_code == 201, added.text
    path = f"/api/customer/addresses/{added.json()['id']}"
    changed = home | {"label": "Work"}
    client = api.client
    assert client.put(path, json=changed, headers=bearer(other)).status_code == 404
    assert client.delete(path, headers=bearer(other)).status_code == 404
    assert client.put(path, json=changed, headers=bearer(mine)).json()["label"] == "Work"
    assert api.get("/api/customer/addresses", other).json() == {"addresses": []}
    assert client.delete(path, headers=bearer(mine)).status_code == 204
    assert api.get("/api/customer/addresses", mine).json() == {"addresses": []}


def test_the_address_limit_holds_in_parallel(
    api: Api, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.modules.customers.router.MAX_ADDRESSES", 3)
    mine = customer(api, inbox)
    home = {"label": "Home", "address": "Flat 2", **NEAR}
    with ThreadPoolExecutor(6) as pool:
        replies = list(
            pool.map(lambda _: post(api, "/customer/addresses", home, mine).status_code, range(6))
        )
    assert sorted(replies) == [201, 201, 201, 409, 409, 409]


# --- Restaurants and riders


@pytest.mark.parametrize("door", ["restaurant", "rider"])
def test_a_partner_account_starts_with_a_confirmed_email(api: Api, inbox: Inbox, door: str) -> None:
    sent = post(api, f"/auth/{door}/register", registration())
    assert login(api, door).status_code == 401  # nothing exists yet
    body = {"request_id": sent.json()["request_id"], "code": last_code(inbox)}
    new = actor(post(api, f"/auth/{door}/confirm", body))
    profile = me(api, new).json()
    assert (profile["name"], profile["phone"]) == ("Meera Iyer", "+919876543210")
    assert profile["approval_status"] is None
    assert login(api, door).status_code == 200


def test_the_owner_of_an_email_cannot_confirm_a_strangers_password(api: Api, inbox: Inbox) -> None:
    mine = post(api, "/auth/rider/register", registration()).json()["request_id"]
    my_code = last_code(inbox)
    post(api, "/auth/rider/register", registration(password="the-strangers-password"))
    strangers_code = last_code(inbox)
    if strangers_code != my_code:
        body = {"request_id": mine, "code": strangers_code}
        assert code(post(api, "/auth/rider/confirm", body)) == "CODE_INVALID"
    body = {"request_id": mine, "code": my_code}
    assert post(api, "/auth/rider/confirm", body).status_code == 200
    assert login(api, "rider", password="the-strangers-password").status_code == 401
    assert login(api, "rider").status_code == 200


def test_replies_do_not_reveal_which_accounts_exist(api: Api, inbox: Inbox) -> None:
    partner(api, inbox, "rider")
    again = post(api, "/auth/rider/register", registration(password="another-password"))
    new = post(api, "/auth/rider/register", registration("new@example.test"))
    assert (again.status_code, set(again.json())) == (new.status_code, set(new.json()))
    assert inbox[-2][:2] == ("owner@example.test", "You already have an account")
    assert login(api, "rider").status_code == 200  # the password did not change

    count = len(inbox)
    for email in ("owner@example.test", "nobody@example.test"):
        assert post(api, "/auth/rider/forgot-password", {"email": email}).status_code == 202
    assert len(inbox) == count + 1
    replies = [login(api, "rider", password="wrong"), login(api, "rider", "nobody@example.test")]
    assert {r.status_code for r in replies} == {401}
    assert len({r.json()["error"]["message"] for r in replies}) == 1


def test_one_email_has_a_separate_account_at_each_door(api: Api, inbox: Inbox) -> None:
    email = "owner@example.test"
    everyone = [
        customer(api, inbox, email),
        partner(api, inbox, "restaurant"),
        partner(api, inbox, "rider"),
    ]
    assert len({who["id"] for who in everyone}) == 3
    # Each door kept its own cookie, and answers only for its own role.
    for door, who in zip(("customer", "restaurant", "rider"), everyone, strict=True):
        reply = post(api, "/auth/refresh", {"portal": door})
        assert actor(reply)["id"] == who["id"]
    assert post(api, "/auth/refresh", {"portal": "staff"}).status_code == 401


def test_a_cookie_does_not_open_another_door(api: Api, inbox: Inbox) -> None:
    customer(api, inbox)
    stolen = api.client.cookies.get("tomato_customer")
    api.client.cookies.clear()
    api.client.cookies.set("tomato_admin", stolen or "", path="/api/auth")
    assert post(api, "/auth/refresh", {"portal": "staff"}).status_code == 401


def test_a_rider_uses_one_phone_at_a_time(api: Api, inbox: Inbox) -> None:
    old = partner(api, inbox, "rider")
    new = actor(login(api, "rider"))
    assert me(api, old).status_code == 401
    assert me(api, new).status_code == 200
    owner = partner(api, inbox, "restaurant")
    login(api, "restaurant")
    assert me(api, owner).status_code == 200  # a kitchen may have several screens


@pytest.mark.parametrize(
    "bad",
    [{"password": "short"}, {"phone": "12345"}, {"phone": "+15551234567"}, {"name": " "}],
)
def test_bad_registrations_are_refused(api: Api, bad: dict[str, str]) -> None:
    assert post(api, "/auth/rider/register", registration(**bad)).status_code == 422


def test_there_is_no_open_door_for_staff_or_customer_passwords(api: Api) -> None:
    assert post(api, "/auth/staff/register", registration()).status_code == 422
    assert post(api, "/auth/customer/register", registration()).status_code == 422
    assert login(api, "customer").status_code == 422


# --- Passwords and sessions


def test_resetting_a_password_signs_everyone_out(api: Api, inbox: Inbox) -> None:
    owner = partner(api, inbox, "restaurant")
    sent = post(api, "/auth/restaurant/forgot-password", {"email": "owner@example.test"})
    body = {
        "request_id": sent.json()["request_id"],
        "code": last_code(inbox),
        "password": "a-brand-new-password",
    }
    assert post(api, "/auth/rider/reset-password", body).status_code == 400
    assert post(api, "/auth/restaurant/reset-password", body).status_code == 204
    assert me(api, owner).status_code == 401
    assert post(api, "/auth/refresh", {"portal": "restaurant"}).status_code == 401
    assert login(api, "restaurant").status_code == 401
    assert login(api, "restaurant", password="a-brand-new-password").status_code == 200


def test_changing_a_password_keeps_only_this_device(api: Api, inbox: Inbox) -> None:
    other = partner(api, inbox, "restaurant")
    this = actor(login(api, "restaurant"))
    change = {"current_password": "wrong", "new_password": "a-brand-new-password"}
    assert code(post(api, "/auth/change-password", change, this)) == "WRONG_PASSWORD"
    change["current_password"] = PASSWORD
    assert post(api, "/auth/change-password", change, this).status_code == 204
    assert (me(api, this).status_code, me(api, other).status_code) == (200, 401)
    shopper = customer(api, inbox)
    assert post(api, "/auth/change-password", change, shopper).status_code == 403


def test_signing_out_ends_the_session_at_once(api: Api, inbox: Inbox) -> None:
    who = customer(api, inbox)
    cookie = api.client.cookies.get("tomato_customer")
    assert post(api, "/auth/logout", {"portal": "customer"}).status_code == 204
    assert me(api, who).status_code == 401
    api.client.cookies.set("tomato_customer", cookie or "", path="/api/auth")
    assert post(api, "/auth/refresh", {"portal": "customer"}).status_code == 401


def test_devices_can_be_closed_one_by_one_or_together(api: Api, inbox: Inbox) -> None:
    first, second, third = (customer(api, inbox) for _ in range(3))
    stranger = customer(api, inbox, "ravi@example.test")
    listed = api.get("/api/auth/sessions", third).json()["sessions"]
    assert [row["current"] for row in listed] == [True, False, False]
    path = f"/api/auth/sessions/{listed[-1]['id']}"
    assert api.client.delete(path, headers=bearer(stranger)).status_code == 404
    assert api.client.delete(path, headers=bearer(third)).status_code == 204
    assert [me(api, who).status_code for who in (first, second, third)] == [401, 200, 200]
    assert post(api, "/auth/sessions/close-others", None, third).status_code == 204
    assert [me(api, who).status_code for who in (second, third)] == [401, 200]
    assert me(api, stranger).status_code == 200


def use_cookie(api: Api, value: str | None) -> Response:
    api.client.cookies.clear()
    api.client.cookies.set("tomato_customer", value or "", path="/api/auth")
    return post(api, "/auth/refresh", {"portal": "customer"})


def test_a_copied_refresh_token_closes_the_session(api: Api, inbox: Inbox) -> None:
    who = customer(api, inbox)
    first = api.client.cookies.get("tomato_customer")
    rotated = use_cookie(api, first)
    assert rotated.status_code == 200
    second = rotated.cookies["tomato_customer"]
    assert second != first
    # Two tabs at once: the older token still works for a moment, but brings no new cookie.
    overlap = use_cookie(api, first)
    assert overlap.status_code == 200
    assert "set-cookie" not in overlap.headers
    with transaction() as session:
        past = func.now() - sessions.OVERLAP * 2
        session.execute(update(AuthSession).values(last_used_at=past))
    assert use_cookie(api, first).status_code == 401
    assert use_cookie(api, second).status_code == 401
    assert me(api, who).status_code == 401


def test_parallel_refreshes_all_succeed(api: Api, inbox: Inbox) -> None:
    customer(api, inbox)
    cookie = api.client.cookies.get("tomato_customer") or ""
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: sessions.refresh(cookie, "CUSTOMER"), range(4)))
    assert sum(r.refresh_token is not None for r in replies) == 1


@pytest.mark.parametrize("cookie", ["", "x", "x.y", f"{NOBODY}.y", NOBODY])
def test_made_up_cookies_are_refused(api: Api, cookie: str) -> None:
    assert use_cookie(api, cookie).status_code == 401
    assert post(api, "/auth/logout", {"portal": "customer"}).status_code == 204


def test_the_cookie_is_out_of_reach_of_scripts_and_other_sites(api: Api, inbox: Inbox) -> None:
    sent = post(api, "/auth/customer/code", {"email": "a@example.test"}).json()["request_id"]
    body = {"request_id": sent, "code": last_code(inbox)}
    reply = post(api, "/auth/customer/verify", body)
    cookie = reply.headers["set-cookie"].lower()
    for part in ("httponly", "secure", "samesite=strict", "path=/api/auth"):
        assert part in cookie
    assert reply.headers["cache-control"] == "no-store"
    with transaction() as session:
        stored = session.scalars(select(AuthSession.token_hash)).one()
    assert stored not in cookie
    # Browsers do not all accept Secure cookies from http://localhost.
    with TestClient(create_app(), base_url="http://localhost") as client:
        local = customer_cookie(Api(client), inbox)
    assert "secure" not in local


def customer_cookie(api: Api, inbox: Inbox) -> str:
    sent = post(api, "/auth/customer/code", {"email": "b@example.test"}).json()["request_id"]
    body = {"request_id": sent, "code": last_code(inbox)}
    return post(api, "/auth/customer/verify", body).headers["set-cookie"].lower()


def test_an_expired_session_ends_its_access_token(api: Api, inbox: Inbox) -> None:
    who = customer(api, inbox)
    with transaction() as session:
        session.execute(update(AuthSession).values(expires_at=func.now()))
    assert me(api, who).status_code == 401
    assert post(api, "/auth/refresh", {"portal": "customer"}).status_code == 401


def test_stale_records_are_removed(api: Api, inbox: Inbox) -> None:
    who = customer(api, inbox)
    remove_stale()
    assert me(api, who).status_code == 200
    with transaction() as session:
        session.execute(update(AuthSession).values(revoked_at=func.now() - timedelta(days=31)))
        session.execute(update(AuthCode).values(expires_at=func.now() - timedelta(days=2)))
    remove_stale()
    with transaction() as session:
        assert session.scalar(select(func.count(AuthSession.id))) == 0
        assert session.scalar(select(func.count(AuthCode.id))) == 0


# --- Staff


@pytest.fixture
def admin(api: Api) -> Callable[..., Response]:
    with transaction() as session:
        session.add(
            User(
                email="boss@example.test",
                role="ADMIN",
                staff_role="SUPER_ADMIN",
                password_hash=hash_password(PASSWORD),
            )
        )
    return lambda **extra: login(api, "staff", "boss@example.test", **extra)


def step_now() -> int:
    return int(time.time()) // two_step.STEP_SECONDS


def test_staff_need_an_authenticator(api: Api, admin: Callable[..., Response]) -> None:
    assert admin(password="wrong").status_code == 401
    first = admin().json()
    assert "access_token" not in first
    assert first["setup_key"] in first["setup_link"]
    # The half-finished sign-in is not an access token.
    assert me(api, {"token": first["two_step_token"]}).status_code == 401
    now = step_now()
    body = {
        "two_step_token": first["two_step_token"],
        "code": two_step.code_at(first["setup_key"], now),
    }
    wrong = body | {"code": f"{(int(body['code']) + 1) % 1_000_000:06}"}
    assert code(post(api, "/auth/staff/two-step", wrong)) == "CODE_INVALID"
    boss = actor(post(api, "/auth/staff/two-step", body))
    assert me(api, boss).json()["staff_role"] == "SUPER_ADMIN"
    assert post(api, "/auth/staff/two-step", body).status_code == 401  # overheard code

    second = admin().json()
    assert second["setup_key"] is None
    with transaction() as session:
        user = session.scalars(select(User)).one()
        assert first["setup_key"] not in (user.totp_secret or "")
    body = {
        "two_step_token": second["two_step_token"],
        "code": two_step.code_at(first["setup_key"], now + 1),
    }
    assert post(api, "/auth/staff/two-step", body).status_code == 200


def test_a_linked_app_cannot_be_replaced_by_an_older_sign_in(
    api: Api, admin: Callable[..., Response]
) -> None:
    mine, theirs = admin().json(), admin().json()
    now = step_now()
    # The second code is from a later step, so only the unknown app can be the reason to refuse it.
    for reply, step, expected in ((mine, now, 200), (theirs, now + 1, 401)):
        body = {
            "two_step_token": reply["two_step_token"],
            "code": two_step.code_at(reply["setup_key"], step),
        }
        assert post(api, "/auth/staff/two-step", body).status_code == expected


def test_only_a_two_step_token_starts_the_second_step(api: Api, inbox: Inbox) -> None:
    who = customer(api, inbox)
    for token in (who["token"], "x.y.z"):
        body = {"two_step_token": token, "code": "123456"}
        assert post(api, "/auth/staff/two-step", body).status_code == 401
    # Even a genuine one is useless for an account that has no authenticator.
    body = {"two_step_token": create_two_step_token(uuid.UUID(who["id"]), None), "code": "123456"}
    assert post(api, "/auth/staff/two-step", body).status_code == 401


def test_authenticator_codes_match_the_standard() -> None:
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # RFC 6238, Appendix B
    assert two_step.code_at(secret, 59 // 30) == "287082"
    assert two_step.code_at(secret, 1111111109 // 30) == "081804"
    assert two_step.code_at(secret, 20000000000 // 30) == "353130"


def test_inviting_changing_and_removing_staff(api: Api, inbox: Inbox) -> None:
    boss = staff("SUPER_ADMIN")
    invitation = {"email": "new@example.test", "name": "Kiran", "staff_role": "SUPPORT"}
    made = post(api, "/staff/team", invitation, boss)
    assert made.status_code == 201, made.text
    assert post(api, "/staff/team", invitation, boss).status_code == 409
    assert inbox[-1][0] == "new@example.test"
    assert login(api, "staff", "new@example.test").status_code == 401  # no password yet
    sent = post(api, "/auth/staff/forgot-password", {"email": "new@example.test"}).json()
    reset = {"request_id": sent["request_id"], "code": last_code(inbox), "password": PASSWORD}
    assert post(api, "/auth/staff/reset-password", reset).status_code == 204
    assert login(api, "staff", "new@example.test").json()["setup_key"]

    def change(who: str, **body: Any) -> Response:
        url = f"/api/staff/team/{who}"
        return api.client.patch(url, json=body, headers=bearer(boss))

    assert change(made.json()["id"], staff_role="OPERATIONS").json()["staff_role"] == "OPERATIONS"
    assert change(boss["id"], staff_role="SUPPORT").status_code == 409
    assert change(str(uuid.uuid4()), is_active=False).status_code == 404
    assert change(made.json()["id"], is_active=False).json()["is_active"] is False
    assert login(api, "staff", "new@example.test").status_code == 401
    actions = [e["action"] for e in api.get("/api/staff/audit", boss).json()["entries"]]
    assert actions == ["team.change", "team.change", "team.invite"]


def test_two_super_admins_cannot_remove_each_other(api: Api) -> None:
    first = staff("SUPER_ADMIN")
    with transaction() as session:
        session.execute(update(User).values(email="first@example.test"))
    second = staff("SUPER_ADMIN")

    def remove(pair: tuple[dict[str, Any], dict[str, Any]]) -> int:
        url = f"/api/staff/team/{pair[1]['id']}"
        body = {"is_active": False}
        return api.client.patch(url, json=body, headers=bearer(pair[0])).status_code

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(remove, [(first, second), (second, first)]))
    with transaction() as session:
        assert session.scalar(select(func.count(User.id)).where(User.is_active)) == 1


def test_the_audit_log_cannot_be_rewritten(api: Api) -> None:
    boss = staff("SUPER_ADMIN")
    invitation = {"email": "new@example.test", "name": "Kiran", "staff_role": "SUPPORT"}
    post(api, "/staff/team", invitation, boss)
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(DBAPIError, match="append-only"), transaction() as session:
            session.execute(text(statement))
    with transaction() as session:
        assert session.scalars(select(AuditEntry.action)).one() == "team.invite"


def test_blocking_a_customer(api: Api, inbox: Inbox) -> None:
    who, helper = customer(api, inbox), staff("OPERATIONS")
    found = api.get("/api/staff/customers?q=ASHA", helper).json()["accounts"]
    assert [account["id"] for account in found] == [who["id"]]
    assert api.get("/api/staff/customers?q=100%25", helper).json()["accounts"] == []
    url = f"/staff/customers/{who['id']}"
    assert post(api, f"{url}/block", {"reason": "Fraud"}, helper).json()["is_active"] is False
    assert me(api, who).status_code == 401
    sent = post(api, "/auth/customer/code", {"email": "asha@example.test"}).json()["request_id"]
    body = {"request_id": sent, "code": last_code(inbox)}
    assert code(post(api, "/auth/customer/verify", body)) == "ACCOUNT_BLOCKED"
    post(api, f"{url}/unblock", {"reason": "Mistake"}, helper)
    assert me(api, customer(api, inbox)).status_code == 200
    owner = partner(api, inbox, "restaurant")
    blocked = post(api, f"/staff/customers/{owner['id']}/block", {"reason": "x"}, helper)
    assert blocked.status_code == 404


# --- Approval


def test_a_restaurant_sells_only_once_approved(api: Api, inbox: Inbox) -> None:
    owner, shopper, helper = partner(api, inbox, "restaurant"), customer(api, inbox), None
    helper = staff("OPERATIONS")
    assert code(api.get("/api/restaurant/application", owner)) == "NOT_APPLIED"
    sent = apply(api, "restaurant", owner, KITCHEN)
    assert sent.status_code == 200, sent.text
    body = sent.json()
    assert (body["status"], body["licence_number"]) == ("PENDING", "13620011000123")
    assert body["tax_number"] == "36AABCU9603R1ZM"
    shop_id = body["restaurant_id"]
    menu = f"/restaurants/{shop_id}/menu"
    assert post(api, menu, {"name": "Soup", "price": 90}, owner).status_code == 201
    assert len(api.get(f"/api{menu}", owner).json()["items"]) == 1

    def on_sale() -> bool:
        listed = api.get("/api/restaurants", shopper).json()["restaurants"]
        ordered = api.order(shopper, {"restaurant_id": shop_id, "delivery_address": place})
        shown = api.get(f"/api{menu}", shopper).status_code == 200
        assert bool(listed) == (ordered.status_code == 201) == shown
        return shown

    place = {"address": "Flat 2", **NEAR}
    assert not on_sale()
    rejected = review(api, helper, "restaurant", shop_id, "REJECT", "The licence has expired")
    assert rejected.json()["status"] == "REJECTED"
    assert "The licence has expired" in inbox[-1][2]
    assert me(api, owner).json()["review_note"] == "The licence has expired"
    assert not on_sale()
    assert review(api, helper, "restaurant", shop_id, "APPROVE").status_code == 409
    assert apply(api, "restaurant", owner, KITCHEN).json()["status"] == "PENDING"
    assert review(api, helper, "restaurant", shop_id, "APPROVE", None).status_code == 200
    assert on_sale()
    assert code(apply(api, "restaurant", owner, KITCHEN)) == "ALREADY_REVIEWED"
    assert review(api, helper, "restaurant", shop_id, "SUSPEND", None).status_code == 422
    assert review(api, helper, "restaurant", shop_id, "SUSPEND", "Hygiene").status_code == 200
    assert not on_sale()
    assert code(apply(api, "restaurant", owner, KITCHEN)) == "ALREADY_REVIEWED"
    assert review(api, helper, "restaurant", shop_id, "REINSTATE").status_code == 200
    assert on_sale()


def test_a_rider_rides_only_once_approved(api: Api, inbox: Inbox) -> None:
    rider, helper = partner(api, inbox, "rider"), staff("OPERATIONS")
    body = apply(api, "rider", rider, SCOOTER).json()
    assert (body["status"], body["vehicle_number"]) == ("PENDING", "TS09AB1234")
    ping = f"/riders/{body['rider_id']}/location"
    assert post(api, ping, NEAR, rider).status_code == 403
    listed = api.get("/api/staff/applications?kind=rider", helper).json()
    assert (listed["total"], listed["applications"][0]["person"]) == (1, "Meera Iyer")
    assert review(api, helper, "rider", body["rider_id"], "APPROVE").status_code == 200
    rider = actor(login(api, "rider"))  # a fresh session, so not the cached refusal
    assert post(api, ping, NEAR, rider).status_code == 200
    review(api, helper, "rider", body["rider_id"], "SUSPEND")
    with transaction() as session:
        assert session.scalars(select(Rider.is_enabled)).one() is False


def test_a_signed_out_rider_stops_pinging(
    api: Api, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.modules.locations.access.CACHE_SECONDS", 1)
    rider, helper = partner(api, inbox, "rider"), staff("OPERATIONS")
    rider_id = apply(api, "rider", rider, SCOOTER).json()["rider_id"]
    review(api, helper, "rider", rider_id, "APPROVE")
    assert post(api, f"/riders/{rider_id}/location", NEAR, rider).status_code == 200
    login(api, "rider")
    time.sleep(1.1)
    assert post(api, f"/riders/{rider_id}/location", NEAR, rider).status_code == 403


def test_the_database_refuses_unapproved_trading(api: Api, inbox: Inbox) -> None:
    apply(api, "rider", partner(api, inbox, "rider"), SCOOTER)
    apply(api, "restaurant", partner(api, inbox, "restaurant"), KITCHEN)
    for change in (
        update(Rider).values(is_enabled=True),
        update(Restaurant).values(is_active=True),
    ):
        with pytest.raises(IntegrityError, match="approved_to_trade"), transaction() as session:
            session.execute(change)


def test_two_reviewers_cannot_both_decide(api: Api, inbox: Inbox) -> None:
    helper = staff("OPERATIONS")
    rider_id = apply(api, "rider", partner(api, inbox, "rider"), SCOOTER).json()["rider_id"]
    with ThreadPoolExecutor(2) as pool:
        replies = list(
            pool.map(
                lambda d: review(api, helper, "rider", rider_id, d).status_code,
                ("APPROVE", "REJECT"),
            )
        )
    assert sorted(replies) == [200, 409]


@pytest.mark.parametrize(
    ("door", "body"),
    [
        ("rider", {"vehicle_type": "SCOOTER"}),
        ("rider", SCOOTER | {"vehicle_type": "HORSE"}),
        ("rider", SCOOTER | {"vehicle_number": "nope"}),
        ("restaurant", KITCHEN | {"licence_number": "123"}),
        ("restaurant", KITCHEN | {"tax_number": "123"}),
        ("restaurant", KITCHEN | {"lat": 95.0}),
    ],
)
def test_bad_applications_are_refused(
    api: Api, inbox: Inbox, door: str, body: dict[str, Any]
) -> None:
    assert apply(api, door, partner(api, inbox, door), body).status_code == 422


def test_a_bicycle_needs_no_papers(api: Api, inbox: Inbox) -> None:
    sent = apply(api, "rider", partner(api, inbox, "rider"), {"vehicle_type": "BICYCLE"})
    assert sent.json()["vehicle_number"] is None


def test_support_staff_look_but_do_not_touch(shop: Shop) -> None:
    support, operations = staff("SUPPORT"), staff("OPERATIONS")
    order_id = shop.order_at("PLACED")["id"]
    assert shop.api.get(f"/api/orders/{order_id}", support).status_code == 200
    assert shop.api.status(support, order_id, "CANCELLED").status_code == 403
    assert shop.api.status(operations, order_id, "CANCELLED").status_code == 200


# --- Every route against every wrong caller

PUBLIC = {
    ("GET", "/api/auth/options"),
    ("GET", "/api/auth/google/start"),
    ("GET", "/api/auth/google/callback"),
    ("POST", "/api/auth/customer/code"),
    ("POST", "/api/auth/customer/verify"),
    ("POST", "/api/auth/staff/login"),
    ("POST", "/api/auth/staff/two-step"),
    ("POST", "/api/auth/{portal}/register"),
    ("POST", "/api/auth/{portal}/confirm"),
    ("POST", "/api/auth/{portal}/login"),
    ("POST", "/api/auth/{portal}/forgot-password"),
    ("POST", "/api/auth/{portal}/reset-password"),
    ("POST", "/api/auth/refresh"),
    ("POST", "/api/auth/logout"),
    ("POST", "/api/payments/webhook"),
    ("POST", "/api/payments/razorpay/webhook"),
    ("POST", "/api/eval/actors"),
    ("GET", "/api/restaurants"),
    ("GET", "/api/places"),
    ("GET", "/api/places/at"),
    ("GET", "/api/restaurants/{restaurant_id}"),
    ("GET", "/api/restaurants/{restaurant_id}/menu"),
    ("GET", "/api/photos/{photo_id}"),
}
ANYONE = {"CUSTOMER", "RESTAURANT", "RIDER", "SUPPORT", "OPERATIONS", "SUPER_ADMIN"}
STAFF = {"SUPPORT", "OPERATIONS", "SUPER_ADMIN"}
MANAGERS = STAFF - {"SUPPORT"}
# Who gets past the role check. A route missing here fails the test until someone decides.
ALLOWED: dict[tuple[str, str], set[str]] = {
    ("GET", "/api/auth/me"): ANYONE,
    ("PATCH", "/api/auth/me"): ANYONE,
    ("GET", "/api/auth/sessions"): ANYONE,
    ("DELETE", "/api/auth/sessions/{session_id}"): ANYONE,
    ("POST", "/api/auth/sessions/close-others"): ANYONE,
    ("POST", "/api/auth/change-password"): ANYONE - {"CUSTOMER"},
    ("GET", "/api/customer/addresses"): {"CUSTOMER"},
    ("POST", "/api/customer/addresses"): {"CUSTOMER"},
    ("PUT", "/api/customer/addresses/{address_id}"): {"CUSTOMER"},
    ("DELETE", "/api/customer/addresses/{address_id}"): {"CUSTOMER"},
    ("GET", "/api/restaurant/application"): {"RESTAURANT"},
    ("PUT", "/api/restaurant/application"): {"RESTAURANT"},
    ("GET", "/api/rider/application"): {"RIDER"},
    ("PUT", "/api/rider/application"): {"RIDER"},
    ("GET", "/api/staff/applications"): STAFF,
    ("POST", "/api/staff/applications/{kind}/{business_id}"): MANAGERS,
    ("GET", "/api/staff/customers"): STAFF,
    ("POST", "/api/staff/customers/{user_id}/block"): MANAGERS,
    ("POST", "/api/staff/customers/{user_id}/unblock"): MANAGERS,
    ("GET", "/api/staff/team"): {"SUPER_ADMIN"},
    ("POST", "/api/staff/team"): {"SUPER_ADMIN"},
    ("PATCH", "/api/staff/team/{user_id}"): {"SUPER_ADMIN"},
    ("POST", "/api/staff/team/{user_id}/reset-two-step"): {"SUPER_ADMIN"},
    ("GET", "/api/staff/audit"): {"SUPER_ADMIN"},
    ("PATCH", "/api/restaurants/{restaurant_id}"): set(),
    ("PUT", "/api/restaurants/{restaurant_id}/photo"): set(),
    ("PUT", "/api/restaurants/{restaurant_id}/menu/{item_id}/photo"): set(),
    ("DELETE", "/api/restaurants/{restaurant_id}/menu/{item_id}"): set(),
    ("POST", "/api/restaurants/{restaurant_id}/menu"): set(),
    ("PATCH", "/api/restaurants/{restaurant_id}/menu/{item_id}"): set(),
    ("PUT", "/api/restaurants/{restaurant_id}/menu/{item_id}/options"): set(),
    ("POST", "/api/orders"): {"CUSTOMER"},
    ("POST", "/api/orders/quote"): {"CUSTOMER"},
    ("GET", "/api/coupons"): {"CUSTOMER"},
    ("GET", "/api/staff/coupons"): STAFF,
    ("POST", "/api/staff/coupons"): MANAGERS,
    ("PATCH", "/api/staff/coupons/{coupon_id}"): MANAGERS,
    ("GET", "/api/orders"): ANYONE,
    ("GET", "/api/orders/{order_id}"): STAFF,
    ("POST", "/api/orders/{order_id}/status"): MANAGERS,
    ("GET", "/api/orders/{order_id}/track"): STAFF,
    ("GET", "/api/orders/{order_id}/route"): STAFF,
    ("POST", "/api/orders/{order_id}/handover"): set(),
    ("GET", "/api/orders/{order_id}/messages"): set(),
    ("POST", "/api/orders/{order_id}/messages"): set(),
    ("GET", "/api/restaurants/{restaurant_id}/arrivals"): set(),
    ("POST", "/api/payments/checkout"): set(),
    ("POST", "/api/payments/razorpay/confirm"): set(),
    ("GET", "/api/operations/refunds"): STAFF,
    ("POST", "/api/operations/refunds/{payment_id}/retry"): STAFF - {"SUPPORT"},
    ("POST", "/api/riders/{rider_id}/location"): set(),
    ("GET", "/api/riders/{rider_id}/offers"): set(),
    ("GET", "/api/riders/{rider_id}/dashboard"): set(),
    ("PATCH", "/api/riders/{rider_id}"): set(),
    ("POST", "/api/riders/{rider_id}/offers/{offer_id}/accept"): set(),
    ("POST", "/api/support/ask"): STAFF,
    ("GET", "/api/operations/overview"): STAFF,
}


@pytest.fixture
def callers(shop: Shop) -> Iterator[dict[str, dict[str, Any]]]:
    """Valid accounts of every kind, none of them connected to the order being asked for."""
    yield {
        "CUSTOMER": shop.other_customer,
        "RESTAURANT": shop.other_restaurant,
        "RIDER": shop.other_rider,
        **{level: staff(level) for level in STAFF},
    }


def test_every_route_refuses_the_wrong_caller(
    shop: Shop, callers: dict[str, dict[str, Any]]
) -> None:
    order_id = shop.order()["id"]  # unpaid, so that nobody can move it on
    paths = shop.api.client.get("/openapi.json").json()["paths"]
    found = {
        (method.upper(), path)
        for path, methods in paths.items()
        for method in methods
        if path.startswith("/api/")
    }
    assert found == PUBLIC | set(ALLOWED), "decide who may call the new route"
    ids = {
        "order_id": order_id,
        "restaurant_id": shop.restaurant["id"],
        "rider_id": shop.rider["id"],
        "kind": "rider",
    }
    bodies: dict[tuple[str, str], Any] = {
        ("POST", "/api/orders/{order_id}/status"): {"status": "ACCEPTED"},
        ("POST", "/api/orders/{order_id}/handover"): {"code": "0000"},
        ("POST", "/api/orders/{order_id}/messages"): {"text": "x"},
        ("POST", "/api/payments/checkout"): {"order_id": order_id},
        ("POST", "/api/payments/razorpay/confirm"): {
            "order_id": order_id,
            "razorpay_payment_id": "pay_1",
            "razorpay_signature": "0" * 64,
        },
        ("POST", "/api/riders/{rider_id}/location"): NEAR,
        ("PATCH", "/api/riders/{rider_id}"): {"accepting_orders": False},
        ("POST", "/api/support/ask"): {"order_id": order_id, "question": "Where is it?"},
        ("POST", "/api/restaurants/{restaurant_id}/menu"): {"name": "x", "price": 1},
        ("PATCH", "/api/restaurants/{restaurant_id}/menu/{item_id}"): {"price": 1},
        ("PATCH", "/api/restaurants/{restaurant_id}"): {"is_accepting_orders": False},
        ("POST", "/api/staff/applications/{kind}/{business_id}"): {"decision": "APPROVE"},
        ("POST", "/api/staff/customers/{user_id}/block"): {"reason": "x"},
        ("POST", "/api/staff/customers/{user_id}/unblock"): {"reason": "x"},
        ("POST", "/api/staff/team"): {
            "email": "x@example.test",
            "name": "x",
            "staff_role": "SUPPORT",
        },
        ("PUT", "/api/customer/addresses/{address_id}"): {"label": "x", "address": "x", **NEAR},
        ("POST", "/api/customer/addresses"): {"label": "x", "address": "x", **NEAR},
        ("PUT", "/api/restaurant/application"): KITCHEN,
        ("PUT", "/api/rider/application"): SCOOTER,
        ("POST", "/api/auth/change-password"): {
            "current_password": "x",
            "new_password": PASSWORD,
        },
        ("POST", "/api/orders"): {"restaurant_id": shop.restaurant["id"]},
        ("POST", "/api/orders/quote"): {"restaurant_id": shop.restaurant["id"]},
        ("PUT", "/api/restaurants/{restaurant_id}/menu/{item_id}/options"): {"groups": []},
        ("POST", "/api/staff/coupons"): {"code": "ROUTES", "kind": "FREE_DELIVERY"},
        ("PATCH", "/api/staff/coupons/{coupon_id}"): {"is_active": False},
    }
    problems = []
    for (method, path), allowed in ALLOWED.items():
        url = re.sub(r"\{(\w+)\}", lambda m: ids.get(m[1], str(uuid.uuid4())), path)
        if path == "/api/staff/applications":
            url += "?kind=rider"
        body = bodies.get((method, path), {})
        send = {"json": body} if method in ("POST", "PUT", "PATCH") else {}
        if shop.api.client.request(method, url, **send).status_code != 401:
            problems.append(f"{method} {path} without a token")
        for role in ANYONE - allowed:
            headers = bearer(callers[role])
            reply = shop.api.client.request(method, url, headers=headers, **send)
            if reply.status_code != 403:
                problems.append(f"{method} {path} as {role}: {reply.status_code}")
        for role in allowed:
            if path.endswith("/track"):
                continue  # an endless reply; test_tracking.py covers it
            headers = bearer(callers[role]) | {"Idempotency-Key": str(uuid.uuid4())}
            reply = shop.api.client.request(method, url, headers=headers, **send)
            if reply.status_code == 403:
                problems.append(f"{method} {path} as {role}: refused")
    assert problems == []


def test_routes_declare_whether_they_need_a_token(api: Api) -> None:
    paths = api.client.get("/openapi.json").json()["paths"]
    for path, methods in paths.items():
        for method, operation in methods.items():
            assert operation["summary"]
            if path.startswith("/api/"):
                public = (method.upper(), path) in PUBLIC
                assert ("security" in operation) is not public, path
    assert "requestBody" in paths["/api/payments/webhook"]["post"]


# --- Limits and production


def test_wrong_passwords_are_limited(api: Api, inbox: Inbox, limited: None) -> None:
    partner(api, inbox, "rider")
    for _ in range(10):
        assert login(api, "rider", password="wrong").status_code == 401
    refused = login(api, "rider")
    assert (refused.status_code, code(refused)) == (429, "RATE_LIMITED")
    assert int(refused.headers["Retry-After"]) > 0
    assert login(api, "restaurant").status_code == 401  # another door counts separately


def test_a_right_password_clears_the_count(
    api: Api, inbox: Inbox, limited: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_auth_per_minute", 1000)
    partner(api, inbox, "rider")
    for _ in range(3):
        for _ in range(6):
            assert login(api, "rider", password="wrong").status_code == 401
        assert login(api, "rider").status_code == 200


def test_codes_and_addresses_are_limited(api: Api, limited: None) -> None:
    def ask(email: str) -> int:
        return post(api, "/auth/customer/code", {"email": email}).status_code

    assert [ask("a@example.test") for _ in range(6)] == [202] * 5 + [429]
    replies = [ask(f"{n}@example.test") for n in range(30)]
    assert 202 in replies
    assert replies[-1] == 429


def test_ordinary_requests_are_limited_per_user(
    shop: Shop, inbox: Inbox, limited: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_user_per_minute", 3)
    who = customer(shop.api, inbox)
    replies = [me(shop.api, who).status_code for _ in range(5)]
    assert 429 in replies
    # The evaluation hook's accounts get ten times as much.
    assert {me(shop.api, shop.customer).status_code for _ in range(5)} == {200}


def test_without_redis_requests_pass_but_sign_in_does_not(
    shop: Shop, limited: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise RedisConnectionError

    monkeypatch.setattr(limits, "get_redis", broken)
    assert me(shop.api, shop.customer).status_code == 200
    assert login(shop.api, "rider").status_code == 503


def test_production_has_no_mock_payments_and_no_sessionless_tokens(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "app_env", "production")
    assert me(shop.api, shop.customer).status_code == 401
    with TestClient(create_app()) as client:
        paths = client.get("/openapi.json").json()["paths"]
    assert "/api/payments/checkout" not in paths
    assert "/api/payments/razorpay/confirm" not in paths
    assert "/api/payments/webhook" in paths


def test_pages_carry_protective_headers(api: Api) -> None:
    headers = api.client.get("/health/live").headers
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "Strict-Transport-Security" in headers
    assert "Content-Security-Policy" not in api.client.get("/docs").headers

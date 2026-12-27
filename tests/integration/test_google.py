"""Sign-in with Google, against a stand-in that signs real tokens."""

import base64
import hashlib
import json
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from pydantic import SecretStr
from sqlalchemy import update

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import User
from app.modules.auth import google
from tests.helpers import Api, bearer, code
from tests.integration.test_accounts import (
    SCOOTER,
    Inbox,
    apply,
    customer,
    login,
    me,
    partner,
    post,
)

ISSUER = "https://google.test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
STRANGER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Google:
    """Plays Google. `claims` is what it says about whoever signs in next."""

    def __init__(self) -> None:
        self.claims: dict[str, Any] = {
            "sub": "1001",
            "email": "Asha.Rao@gmail.com",
            "email_verified": True,
            "name": "Asha Rao",
        }
        self.key, self.key_id, self.algorithm = KEY, "k1", "RS256"
        self.asked: dict[str, str] = {}
        self.down = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        path = request.url.path
        if path.endswith("openid-configuration"):
            names = {"authorization_endpoint": "auth", "token_endpoint": "token", "jwks_uri": "k"}
            return httpx.Response(200, json={k: f"{ISSUER}/{v}" for k, v in names.items()})
        if path == "/k":
            key = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))
            return httpx.Response(200, json={"keys": [key | {"kid": "k1", "use": "sig"}]})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        proof = hashlib.sha256(form["code_verifier"].encode()).digest()
        proven = base64.urlsafe_b64encode(proof).rstrip(b"=").decode()
        if form["code"] != "good" or proven != self.asked["code_challenge"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        assert form["client_secret"] == "shh"
        now = int(time.time())
        said = {"iss": ISSUER, "aud": "our-app", "iat": now, "exp": now + 3600}
        claims = said | {"nonce": self.asked["nonce"]} | self.claims
        token = jwt.encode(claims, self.key, algorithm=self.algorithm, headers={"kid": self.key_id})
        return httpx.Response(200, json={"id_token": token})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Google]:
    settings, stand_in = get_settings(), Google()
    monkeypatch.setattr(settings, "google_client_id", "our-app")
    monkeypatch.setattr(settings, "google_client_secret", SecretStr("shh"))
    monkeypatch.setattr(settings, "google_issuer_url", ISSUER)
    monkeypatch.setattr(settings, "public_url", "https://testserver")
    monkeypatch.setattr(google, "_kept", {})
    client = httpx.Client(transport=httpx.MockTransport(stand_in.handle))
    monkeypatch.setattr(google, "get_client", lambda: client)
    yield stand_in


def start(api: Api, fake: Google, portal: str = "customer", next: str = "/checkout") -> str:
    reply = api.client.get(
        "/api/auth/google/start", params={"portal": portal, "next": next}, follow_redirects=False
    )
    assert reply.status_code == 303, reply.text
    query = parse_qs(urlsplit(reply.headers["location"]).query)
    fake.asked = {k: v[0] for k, v in query.items()}
    assert fake.asked["redirect_uri"] == "https://testserver/api/auth/google/callback"
    return fake.asked["state"]


def back(api: Api, **query: str) -> str:
    reply = api.client.get("/api/auth/google/callback", params=query, follow_redirects=False)
    assert reply.status_code == 303, reply.text
    where: str = reply.headers["location"]
    return where


def arrive(api: Api, fake: Google, portal: str = "customer") -> str:
    return back(api, state=start(api, fake, portal), code="good")


def session(api: Api, portal: str) -> dict[str, Any]:
    reply = post(api, "/auth/refresh", {"portal": portal})
    assert reply.status_code == 200, reply.text
    return {"token": reply.json()["access_token"], "id": reply.json()["user"]["id"]}


def test_the_first_sign_in_opens_a_named_account(api: Api, fake: Google) -> None:
    assert api.client.get("/api/auth/options").json() == {"google": True}
    assert arrive(api, fake) == "/login?next=%2Fcheckout#signed-in"
    first = session(api, "customer")
    about = me(api, first).json()
    assert (about["name"], about["email"]) == ("Asha Rao", "asha.rao@gmail.com")
    assert about["has_google"] and not about["has_password"]
    # Later the address and name at Google change; the account stays the same one.
    fake.claims |= {"email": "other@gmail.com", "name": "Someone"}
    arrive(api, fake)
    again = session(api, "customer")
    assert again["id"] == first["id"]
    assert me(api, again).json()["name"] == "Asha Rao"


def test_it_joins_the_account_with_the_same_email(api: Api, fake: Google, inbox: Inbox) -> None:
    by_code = customer(api, inbox, "asha.rao@gmail.com")
    arrive(api, fake)
    assert session(api, "customer")["id"] == by_code["id"]
    assert me(api, by_code).json()["name"] == "Asha Rao"  # it had none
    fake.claims["sub"] = "2002"  # another Google account now has this address
    assert "problem=taken" in arrive(api, fake)


def test_each_role_is_a_separate_account(api: Api, fake: Google, inbox: Inbox) -> None:
    owner = partner(api, inbox, "restaurant", "asha.rao@gmail.com")
    assert arrive(api, fake, "restaurant") == "/restaurant#signed-in"
    assert session(api, "restaurant")["id"] == owner["id"]
    assert me(api, owner).json()["name"] == "Meera Iyer"  # what she told us stays
    assert login(api, "restaurant", "asha.rao@gmail.com").status_code == 200
    assert arrive(api, fake, "rider") == "/rider#signed-in"
    assert session(api, "rider")["id"] != owner["id"]


def test_a_rider_adds_a_phone_before_applying(api: Api, fake: Google) -> None:
    arrive(api, fake, "rider")
    rider = session(api, "rider")
    assert code(apply(api, "rider", rider, SCOOTER)) == "PROFILE_INCOMPLETE"
    changed = api.client.patch("/api/auth/me", json={"phone": "98765 43210"}, headers=bearer(rider))
    assert changed.status_code == 200
    assert apply(api, "rider", rider, SCOOTER).status_code == 200


@pytest.mark.parametrize(
    "claims",
    [
        {"email_verified": False},
        {"email_verified": "true"},
        {"email": "asha@elsewhere.test"},  # not a mailbox that Google runs
        {"email": "asha@gmail.com.evil.test"},
    ],
)
def test_an_address_google_cannot_vouch_for_opens_nothing(
    api: Api, fake: Google, claims: dict[str, Any]
) -> None:
    fake.claims |= claims
    assert "problem=email" in arrive(api, fake)
    assert post(api, "/auth/refresh", {"portal": "customer"}).status_code == 401


def test_a_business_address_run_by_google_works(api: Api, fake: Google) -> None:
    fake.claims |= {"email": "asha@cafe.test", "hd": "cafe.test"}
    assert arrive(api, fake).endswith("#signed-in")


def forge(**claims: Any) -> Callable[[Google], None]:
    return lambda fake: fake.claims.update(claims)


def wrong_key(fake: Google) -> None:
    fake.key = STRANGER


def unknown_key(fake: Google) -> None:
    fake.key, fake.key_id = STRANGER, "k2"


def shared_secret(fake: Google) -> None:
    fake.key, fake.algorithm = "our-app-our-app-our-app-our-app-", "HS256"  # type: ignore[assignment]


@pytest.mark.parametrize(
    "tamper",
    [
        forge(aud="another-app"),
        forge(iss="https://evil.test"),
        forge(exp=int(time.time()) - 600),
        forge(nonce="another-attempt"),
        wrong_key,
        unknown_key,
        shared_secret,
    ],
)
def test_a_false_statement_signs_nobody_in(
    api: Api, fake: Google, tamper: Callable[[Google], None]
) -> None:
    tamper(fake)
    assert "problem=failed" in arrive(api, fake)
    assert post(api, "/auth/refresh", {"portal": "customer"}).status_code == 401


def test_only_the_browser_that_started_can_finish(api: Api, fake: Google) -> None:
    state = start(api, fake)
    assert "problem=failed" in back(api, state="guess", code="good")
    assert "problem=expired" in back(api, state=state, code="good")  # one try per attempt
    state = start(api, fake)
    api.client.cookies.clear()
    assert "problem=expired" in back(api, state=state, code="good")


def test_an_old_attempt_has_expired(
    api: Api, fake: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(google, "ATTEMPT_SECONDS", -1)
    _, cookie = google.begin("customer", "/")
    assert google.read_attempt(cookie) is None


def test_changing_your_mind_and_a_bad_code(api: Api, fake: Google) -> None:
    where = back(api, state=start(api, fake, "rider"), error="access_denied")
    assert where == "/rider?problem=cancelled"
    assert "problem=failed" in back(api, state=start(api, fake), code="bad")


@pytest.mark.parametrize("next", ["https://evil.test", "//evil.test", "/\\evil.test", "/\t/x"])
def test_it_never_leads_to_another_site(api: Api, fake: Google, next: str) -> None:
    assert back(api, state=start(api, fake, next=next), code="good") == "/login?next=%2F#signed-in"


def test_a_blocked_customer_stays_out(api: Api, fake: Google) -> None:
    arrive(api, fake)
    who = session(api, "customer")
    with transaction() as db:
        db.execute(update(User).where(User.id == who["id"]).values(is_active=False))
    assert "problem=blocked" in arrive(api, fake)


def test_staff_cannot_use_it_and_it_can_be_off(
    api: Api, fake: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "/api/auth/google/start"
    assert api.client.get(url, params={"portal": "staff"}).status_code == 422
    fake.down = True
    down = api.client.get(url, params={"portal": "rider"}, follow_redirects=False)
    assert down.headers["location"] == "/rider?problem=failed"
    monkeypatch.setattr(get_settings(), "google_client_id", "")
    assert api.client.get("/api/auth/options").json() == {"google": False}
    assert api.client.get(url, params={"portal": "rider"}).status_code == 404

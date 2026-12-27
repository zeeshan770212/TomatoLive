"""Sign-in with Google through OpenID Connect: authorization code, PKCE, state, and nonce.

The browser never holds a Google token. It carries only a one-time code to `/callback`, and the
server exchanges that for a signed statement of who the person is.
"""

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.fernet import InvalidToken

from app.config import get_settings
from app.modules.auth.security import decrypt, encrypt

logger = logging.getLogger(__name__)

ATTEMPT_SECONDS = 600
_KEEP_SECONDS = 3600
_kept: dict[str, tuple[float, dict[str, Any]]] = {}


class SignInProblem(Exception):
    """`reason` goes back to the sign-in page, which explains it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Attempt:
    """One press of the button. Kept encrypted in that browser's cookie, so that nobody can
    finish a sign-in in someone else's browser."""

    portal: str
    next: str
    state: str
    nonce: str
    verifier: str
    expires: float


@dataclass(frozen=True)
class Person:
    subject: str  # Google's permanent ID; an address can change hands
    email: str
    name: str | None
    email_is_theirs: bool


@lru_cache
def get_client() -> httpx.Client:
    return httpx.Client(timeout=5)


def is_enabled() -> bool:
    settings = get_settings()
    return bool(settings.google_client_id and settings.google_client_secret)


def _callback_url() -> str:
    return f"{get_settings().public_url.rstrip('/')}/api/auth/google/callback"


def begin(portal: str, next_page: str) -> tuple[str, str]:
    """Google's address for this attempt, and the cookie that remembers it."""
    attempt = Attempt(
        portal,
        next_page,
        state=secrets.token_urlsafe(24),
        nonce=secrets.token_urlsafe(24),
        verifier=secrets.token_urlsafe(48),
        expires=time.time() + ATTEMPT_SECONDS,
    )
    digest = hashlib.sha256(attempt.verifier.encode()).digest()
    query = {
        "client_id": get_settings().google_client_id,
        "redirect_uri": _callback_url(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": attempt.state,
        "nonce": attempt.nonce,
        "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "prompt": "select_account",  # shared phones and family computers
    }
    address = _get(_discovery_url())["authorization_endpoint"]
    return f"{address}?{urlencode(query)}", encrypt(json.dumps(asdict(attempt)))


def read_attempt(cookie: str | None) -> Attempt | None:
    try:
        attempt = Attempt(**json.loads(decrypt(cookie or "")))
    except (InvalidToken, ValueError, TypeError):
        return None
    return attempt if attempt.expires > time.time() else None


def finish(attempt: Attempt, state: str, code: str) -> Person:
    if not hmac.compare_digest(state.encode(), attempt.state.encode()):
        raise SignInProblem("failed")
    settings = get_settings()
    secret = settings.google_client_secret
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": settings.google_client_id,
        "client_secret": secret.get_secret_value() if secret else "",
        "redirect_uri": _callback_url(),
        "code_verifier": attempt.verifier,
    }
    try:
        reply = get_client().post(_get(_discovery_url())["token_endpoint"], data=form)
        reply.raise_for_status()
        claims = _verified(reply.json()["id_token"])
    except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError, TypeError) as error:
        logger.warning("google.sign_in_failed", extra={"error_type": type(error).__name__})
        raise SignInProblem("failed") from error
    if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), attempt.nonce.encode()):
        raise SignInProblem("failed")
    email = str(claims.get("email", "")).strip().lower()
    # Google answers for its own addresses and those of its business customers. For any other it
    # only knows that the person could read that mailbox once, perhaps years ago.
    runs_mailbox = email.endswith("@gmail.com") or bool(claims.get("hd"))
    return Person(
        subject=str(claims["sub"]),
        email=email,
        name=" ".join(str(claims.get("name") or "").split())[:120] or None,
        email_is_theirs=claims.get("email_verified") is True and runs_mailbox,
    )


def _verified(token: str) -> dict[str, Any]:
    keys_url = _get(_discovery_url())["jwks_uri"]
    wanted = jwt.get_unverified_header(token).get("kid")
    for fresh in (False, True):  # Google changes its keys now and then
        for key in jwt.PyJWKSet.from_dict(_get(keys_url, fresh=fresh)).keys:
            if key.key_id == wanted:
                claims: dict[str, Any] = jwt.decode(
                    token,
                    key.key,
                    algorithms=["RS256"],
                    audience=get_settings().google_client_id,
                    issuer=get_settings().google_issuer_url,
                    leeway=60,
                    options={"require": ["sub", "aud", "iss", "exp", "iat"]},
                )
                return claims
    raise jwt.InvalidKeyError("unknown signing key")


def _discovery_url() -> str:
    return f"{get_settings().google_issuer_url}/.well-known/openid-configuration"


def _get(url: str, fresh: bool = False) -> dict[str, Any]:
    kept = _kept.get(url)
    if kept and not fresh and kept[0] > time.monotonic():
        return kept[1]
    reply = get_client().get(url)
    reply.raise_for_status()
    found: dict[str, Any] = reply.json()
    _kept[url] = time.monotonic() + _KEEP_SECONDS, found
    return found

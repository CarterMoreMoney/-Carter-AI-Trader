"""Signed access tokens (JWT, HS256) and opaque refresh tokens."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from carter.security.rbac import Role

ISSUER = "carter-ai-trader"
ALGORITHM = "HS256"


class TokenError(Exception):
    pass


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    roles: frozenset[Role]
    session_id: uuid.UUID
    expires_at: datetime


@dataclass(frozen=True)
class MfaClaims:
    user_id: uuid.UUID
    challenge_id: str


def hash_refresh_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


def new_refresh_token() -> tuple[str, bytes]:
    token = secrets.token_urlsafe(32)
    return token, hash_refresh_token(token)


class TokenService:
    def __init__(
        self,
        signing_key: str,
        access_minutes: int,
        clock: Callable[[], datetime],
        mfa_minutes: int = 5,
    ) -> None:
        if len(signing_key) < 32:
            raise ValueError("signing key must be at least 32 characters")
        self._key = signing_key
        self._access = timedelta(minutes=access_minutes)
        self._mfa = timedelta(minutes=mfa_minutes)
        self._clock = clock

    def _encode(self, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self._key, algorithm=ALGORITHM)

    def _decode(self, token: str, expected_type: str) -> dict[str, Any]:
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._key,
                algorithms=[ALGORITHM],
                issuer=ISSUER,
                options={"require": ["exp", "iat", "sub", "typ", "iss"], "verify_exp": False},
            )
        except jwt.PyJWTError as exc:
            raise TokenError("invalid token") from exc
        if claims.get("typ") != expected_type:
            raise TokenError("wrong token type")
        # Expiry is checked against the injected clock so tests can control time.
        if self._clock().timestamp() >= float(claims["exp"]):
            raise TokenError("token expired")
        return claims

    def issue_access(
        self, user_id: uuid.UUID, roles: frozenset[Role], session_id: uuid.UUID
    ) -> tuple[str, datetime]:
        now = self._clock()
        expires = now + self._access
        token = self._encode(
            {
                "iss": ISSUER,
                "sub": str(user_id),
                "typ": "access",
                "roles": sorted(r.value for r in roles),
                "sid": str(session_id),
                "iat": int(now.timestamp()),
                "exp": int(expires.timestamp()),
                "jti": secrets.token_hex(8),
            }
        )
        return token, expires

    def decode_access(self, token: str) -> AccessClaims:
        c = self._decode(token, "access")
        try:
            return AccessClaims(
                user_id=uuid.UUID(c["sub"]),
                roles=frozenset(Role(r) for r in c["roles"]),
                session_id=uuid.UUID(c["sid"]),
                expires_at=datetime.fromtimestamp(c["exp"], UTC),
            )
        except (KeyError, ValueError) as exc:
            raise TokenError("malformed token") from exc

    def issue_mfa(self, user_id: uuid.UUID) -> str:
        now = self._clock()
        return self._encode(
            {
                "iss": ISSUER,
                "sub": str(user_id),
                "typ": "mfa",
                "cid": secrets.token_hex(8),
                "iat": int(now.timestamp()),
                "exp": int((now + self._mfa).timestamp()),
            }
        )

    def decode_mfa(self, token: str) -> MfaClaims:
        c = self._decode(token, "mfa")
        try:
            return MfaClaims(user_id=uuid.UUID(c["sub"]), challenge_id=str(c["cid"]))
        except (KeyError, ValueError) as exc:
            raise TokenError("malformed token") from exc

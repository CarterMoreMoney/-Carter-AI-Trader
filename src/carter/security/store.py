"""User and session records, storage interfaces and in-memory implementations.

The in-memory stores back the unit tests and the development server. The
PostgreSQL stores in ``carter.db.postgres`` implement the same interfaces.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from carter.security.rbac import Role


@dataclass(frozen=True)
class User:
    id: uuid.UUID
    email: str
    password_hash: str
    roles: frozenset[Role]
    totp_secret_enc: bytes | None = None
    totp_last_step: int | None = None
    is_active: bool = True
    failed_logins: int = 0
    failed_totp: int = 0
    locked_until: datetime | None = None


@dataclass(frozen=True)
class RefreshToken:
    id: uuid.UUID
    user_id: uuid.UUID
    family_id: uuid.UUID
    token_hash: bytes
    device: str | None
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    replaced_by: uuid.UUID | None = None


class UserStore(Protocol):
    def add(self, user: User) -> None: ...
    def get(self, user_id: uuid.UUID) -> User | None: ...
    def get_by_email(self, email: str) -> User | None: ...
    def save(self, user: User) -> None: ...


class RefreshTokenStore(Protocol):
    def add(self, token: RefreshToken) -> None: ...
    def get_by_hash(self, token_hash: bytes) -> RefreshToken | None: ...
    def rotate(self, old: RefreshToken, new: RefreshToken, at: datetime) -> bool:
        """Revoke ``old`` and store ``new`` atomically; False if ``old`` was already revoked."""
        ...
    def revoke_family(self, family_id: uuid.UUID, at: datetime) -> int: ...
    def family_active(self, family_id: uuid.UUID, at: datetime) -> bool: ...
    def devices_for(self, user_id: uuid.UUID) -> set[str]: ...


class DuplicateUser(ValueError):
    pass


class InMemoryUserStore:
    def __init__(self) -> None:
        self._by_id: dict[uuid.UUID, User] = {}
        self._lock = threading.Lock()

    def add(self, user: User) -> None:
        with self._lock:
            if any(u.email == user.email for u in self._by_id.values()):
                raise DuplicateUser(user.email)
            self._by_id[user.id] = user

    def get(self, user_id: uuid.UUID) -> User | None:
        with self._lock:
            return self._by_id.get(user_id)

    def get_by_email(self, email: str) -> User | None:
        with self._lock:
            return next((u for u in self._by_id.values() if u.email == email), None)

    def save(self, user: User) -> None:
        with self._lock:
            if user.id not in self._by_id:
                raise KeyError(user.id)
            self._by_id[user.id] = user


class InMemoryRefreshTokenStore:
    def __init__(self) -> None:
        self._tokens: dict[uuid.UUID, RefreshToken] = {}
        self._lock = threading.Lock()

    def add(self, token: RefreshToken) -> None:
        with self._lock:
            self._tokens[token.id] = token

    def get_by_hash(self, token_hash: bytes) -> RefreshToken | None:
        with self._lock:
            return next((t for t in self._tokens.values() if t.token_hash == token_hash), None)

    def rotate(self, old: RefreshToken, new: RefreshToken, at: datetime) -> bool:
        with self._lock:
            current = self._tokens.get(old.id)
            if current is None or current.revoked_at is not None:
                return False
            self._tokens[old.id] = replace(current, revoked_at=at, replaced_by=new.id)
            self._tokens[new.id] = new
            return True

    def revoke_family(self, family_id: uuid.UUID, at: datetime) -> int:
        with self._lock:
            count = 0
            for key, token in list(self._tokens.items()):
                if token.family_id == family_id and token.revoked_at is None:
                    self._tokens[key] = replace(token, revoked_at=at)
                    count += 1
            return count

    def family_active(self, family_id: uuid.UUID, at: datetime) -> bool:
        with self._lock:
            return any(
                t.family_id == family_id and t.revoked_at is None and t.expires_at > at
                for t in self._tokens.values()
            )

    def devices_for(self, user_id: uuid.UUID) -> set[str]:
        with self._lock:
            return {t.device for t in self._tokens.values() if t.user_id == user_id and t.device}

    def all(self) -> list[RefreshToken]:
        with self._lock:
            return list(self._tokens.values())

"""Sign-in, two-factor verification, sessions and request authentication.

Sign-in is two steps: password, then a 6-digit code from an authenticator app.
Every outcome is written to the audit log; events that should reach your phone
carry ``"alert": true`` in their details (delivery arrives with the mobile app).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from carter.audit.log import ActorType, AuditWriter
from carter.config import Settings
from carter.security import passwords, totp
from carter.security.crypto import SecretCipher
from carter.security.rbac import Role
from carter.security.store import RefreshToken, RefreshTokenStore, User, UserStore
from carter.security.tokens import TokenError, TokenService, hash_refresh_token, new_refresh_token


class AuthenticationFailed(Exception):
    """Deliberately vague: the caller learns only that sign-in did not succeed."""

    def __init__(self) -> None:
        super().__init__("sign-in failed")


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    email: str
    roles: frozenset[Role]
    session_id: uuid.UUID


@dataclass(frozen=True)
class Enrolment:
    user: User
    totp_secret: str
    provisioning_uri: str


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AuthService:
    def __init__(
        self,
        *,
        users: UserStore,
        refresh_tokens: RefreshTokenStore,
        audit: AuditWriter,
        tokens: TokenService,
        cipher: SecretCipher,
        settings: Settings,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._users = users
        self._refresh = refresh_tokens
        self._audit = audit
        self._tokens = tokens
        self._cipher = cipher
        self._settings = settings
        self._clock = clock

    # -- helpers ---------------------------------------------------------------

    def _log(self, action: str, actor: str, user_id: uuid.UUID | None = None,
             **details: object) -> None:
        self._audit.record(
            actor_type=ActorType.USER if user_id else ActorType.SYSTEM,
            actor_id=actor,
            action=action,
            entity="user",
            entity_id=str(user_id) if user_id else None,
            details=details,
        )

    def _locked(self, user: User, now: datetime) -> bool:
        return user.locked_until is not None and user.locked_until > now

    def _issue_session(self, user: User, family_id: uuid.UUID, device: str | None) -> tuple[
        TokenPair, RefreshToken
    ]:
        now = self._clock()
        plain, digest = new_refresh_token()
        refresh = RefreshToken(
            id=uuid.uuid4(),
            user_id=user.id,
            family_id=family_id,
            token_hash=digest,
            device=device,
            created_at=now,
            expires_at=now + timedelta(days=self._settings.refresh_token_days),
        )
        access, access_exp = self._tokens.issue_access(user.id, user.roles, family_id)
        return TokenPair(access, access_exp, plain, refresh.expires_at), refresh

    # -- user management -------------------------------------------------------

    def create_user(
        self, email: str, password: str, roles: Iterable[Role], created_by: str
    ) -> Enrolment:
        role_set = frozenset(roles)
        if not role_set:
            raise ValueError("a user needs at least one role")
        email = email.strip().lower()
        secret = totp.generate_secret()
        user_id = uuid.uuid4()
        user = User(
            id=user_id,
            email=email,
            password_hash=passwords.hash_password(password),
            roles=role_set,
            totp_secret_enc=self._cipher.encrypt(secret, context=str(user_id)),
        )
        self._users.add(user)
        self._log("user.created", created_by, user_id, email=email,
                  roles=sorted(r.value for r in role_set))
        return Enrolment(user, secret, totp.provisioning_uri(secret, email))

    # -- sign-in ----------------------------------------------------------------

    def login_password(self, email: str, password: str, *, device: str | None = None,
                       ip: str | None = None) -> str:
        """Check the password; return a short-lived token for the two-factor step."""
        now = self._clock()
        email = email.strip().lower()
        user = self._users.get_by_email(email)
        if user is None or not user.is_active:
            passwords.dummy_verify()
            self._log("auth.login_failed", "anonymous", None, email=email, ip=ip,
                      reason="unknown_or_inactive")
            raise AuthenticationFailed
        if self._locked(user, now):
            self._log("auth.login_blocked", email, user.id, ip=ip, reason="locked", alert=True)
            raise AuthenticationFailed
        if not passwords.verify_password(password, user.password_hash):
            failures = user.failed_logins + 1
            if failures >= self._settings.login_max_failures:
                locked = now + timedelta(minutes=self._settings.login_lockout_minutes)
                self._users.save(replace(user, failed_logins=0, locked_until=locked))
                self._log("auth.account_locked", email, user.id, ip=ip, reason="password",
                          until=locked, alert=True)
            else:
                self._users.save(replace(user, failed_logins=failures))
                self._log("auth.login_failed", email, user.id, ip=ip, reason="password",
                          failures=failures)
            raise AuthenticationFailed
        self._users.save(replace(user, failed_logins=0))
        self._log("auth.password_ok", email, user.id, ip=ip, device=device)
        return self._tokens.issue_mfa(user.id)

    def verify_totp(self, mfa_token: str, code: str, *, device: str | None = None,
                    ip: str | None = None) -> TokenPair:
        now = self._clock()
        try:
            claims = self._tokens.decode_mfa(mfa_token)
        except TokenError as exc:
            raise AuthenticationFailed from exc
        user = self._users.get(claims.user_id)
        if user is None or not user.is_active or user.totp_secret_enc is None:
            raise AuthenticationFailed
        if self._locked(user, now):
            self._log("auth.login_blocked", user.email, user.id, ip=ip, reason="locked",
                      alert=True)
            raise AuthenticationFailed
        secret = self._cipher.decrypt(user.totp_secret_enc, context=str(user.id))
        step = totp.verify(secret, code, now.timestamp(), user.totp_last_step)
        if step is None:
            failures = user.failed_totp + 1
            if failures >= self._settings.totp_max_failures:
                locked = now + timedelta(minutes=self._settings.login_lockout_minutes)
                self._users.save(replace(user, failed_totp=0, locked_until=locked))
                self._log("auth.account_locked", user.email, user.id, ip=ip, reason="totp",
                          until=locked, alert=True)
            else:
                self._users.save(replace(user, failed_totp=failures))
                self._log("auth.totp_failed", user.email, user.id, ip=ip, failures=failures)
            raise AuthenticationFailed
        known_devices = self._refresh.devices_for(user.id)
        user = replace(user, totp_last_step=step, failed_totp=0)
        self._users.save(user)
        pair, refresh = self._issue_session(user, uuid.uuid4(), device)
        self._refresh.add(refresh)
        new_device = device is not None and device not in known_devices
        self._log("auth.login_succeeded", user.email, user.id, ip=ip, device=device,
                  session=str(refresh.family_id), new_device=new_device, alert=new_device)
        return pair

    # -- sessions -----------------------------------------------------------------

    def refresh(self, refresh_token: str, *, device: str | None = None) -> TokenPair:
        now = self._clock()
        record = self._refresh.get_by_hash(hash_refresh_token(refresh_token))
        if record is None:
            raise AuthenticationFailed
        if record.revoked_at is not None:
            # A used token came back: it was probably stolen. End the whole session.
            revoked = self._refresh.revoke_family(record.family_id, now)
            self._log("auth.refresh_reuse_detected", str(record.user_id), record.user_id,
                      session=str(record.family_id), revoked=revoked, alert=True)
            raise AuthenticationFailed
        if record.expires_at <= now:
            raise AuthenticationFailed
        user = self._users.get(record.user_id)
        if user is None or not user.is_active or self._locked(user, now):
            raise AuthenticationFailed
        pair, new = self._issue_session(user, record.family_id, device or record.device)
        if not self._refresh.rotate(record, new, now):
            revoked = self._refresh.revoke_family(record.family_id, now)
            self._log("auth.refresh_reuse_detected", user.email, user.id,
                      session=str(record.family_id), revoked=revoked, alert=True)
            raise AuthenticationFailed
        self._log("auth.refreshed", user.email, user.id, session=str(record.family_id))
        return pair

    def logout(self, refresh_token: str) -> None:
        record = self._refresh.get_by_hash(hash_refresh_token(refresh_token))
        if record is None:
            return
        self._refresh.revoke_family(record.family_id, self._clock())
        self._log("auth.logout", str(record.user_id), record.user_id,
                  session=str(record.family_id))

    def authenticate(self, access_token: str) -> Principal:
        """Turn a bearer token into the current user, with their current roles."""
        now = self._clock()
        try:
            claims = self._tokens.decode_access(access_token)
        except TokenError as exc:
            raise AuthenticationFailed from exc
        user = self._users.get(claims.user_id)
        if user is None or not user.is_active or self._locked(user, now):
            raise AuthenticationFailed
        if not self._refresh.family_active(claims.session_id, now):
            raise AuthenticationFailed
        return Principal(user.id, user.email, user.roles, claims.session_id)

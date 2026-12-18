from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.exceptions import InvalidTag

from carter.security import passwords, totp
from carter.security.crypto import SecretCipher
from carter.security.rbac import Permission, PermissionDenied, Role, permissions_for, require
from carter.security.tokens import TokenError, TokenService

GOOD = "correct horse battery staple"


def test_password_hash_round_trip() -> None:
    stored = passwords.hash_password(GOOD)
    assert stored.startswith("scrypt$32768$8$1$")
    assert passwords.verify_password(GOOD, stored)
    assert not passwords.verify_password(GOOD + "!", stored)
    assert passwords.hash_password(GOOD) != stored  # unique salt


@pytest.mark.parametrize("bad", ["short", " leading-space-pw", "aaaaaaaaaaaaaaaa", "x" * 129])
def test_password_policy(bad: str) -> None:
    with pytest.raises(passwords.PasswordPolicyError):
        passwords.hash_password(bad)


def test_malformed_hash_never_verifies() -> None:
    assert not passwords.verify_password(GOOD, "scrypt$bad")
    assert not passwords.verify_password(GOOD, "bcrypt$1$2$3$4$5")


RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    ("unix", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_matches_rfc6238_vectors(unix: int, expected: str) -> None:
    assert totp.code_at_step(RFC_SECRET, totp.current_step(unix), digits=8) == expected


def test_totp_window_and_replay_protection() -> None:
    secret = totp.generate_secret()
    t = 1_800_000_000.0
    step = totp.current_step(t)
    code = totp.code_at_step(secret, step)
    assert totp.verify(secret, code, t, None) == step
    assert totp.verify(secret, code, t + 30, None) == step  # one step late is fine
    assert totp.verify(secret, code, t + 90, None) is None  # too late
    assert totp.verify(secret, code, t, last_step=step) is None  # replay refused
    assert totp.verify(secret, "12345", t, None) is None
    assert totp.verify(secret, "abcdef", t, None) is None


def test_provisioning_uri() -> None:
    uri = totp.provisioning_uri("ABC", "me@example.com")
    assert uri.startswith("otpauth://totp/Carter%20AI%20Trader%3Ame%40example.com?secret=ABC")


def test_cipher_binds_context() -> None:
    cipher = SecretCipher(SecretCipher.generate_key())
    blob = cipher.encrypt("JBSWY3DPEHPK3PXP", context="user-1")
    assert cipher.decrypt(blob, context="user-1") == "JBSWY3DPEHPK3PXP"
    with pytest.raises(InvalidTag):
        cipher.decrypt(blob, context="user-2")
    with pytest.raises(ValueError):
        SecretCipher(base64.b64encode(b"short").decode())


def test_role_permissions_matrix() -> None:
    assert permissions_for([Role.VIEWER]) == {Permission.VIEW}
    trader = permissions_for([Role.TRADER])
    assert Permission.KILL_SWITCH in trader
    assert Permission.CLOSE_POSITIONS in trader
    for admin_only in (Permission.RESET_KILL_SWITCH, Permission.CHANGE_MODE,
                       Permission.CHANGE_RISK, Permission.MANAGE_USERS,
                       Permission.LEDGER_ADJUST, Permission.VIEW_AUDIT,
                       Permission.APPROVE_SYMBOLS):
        assert admin_only not in trader
    assert permissions_for([Role.ADMIN]) == set(Permission)
    with pytest.raises(PermissionDenied):
        require([Role.VIEWER], Permission.KILL_SWITCH)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 14, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_access_tokens_expire_and_are_typed() -> None:
    clock = Clock()
    svc = TokenService("k" * 40, access_minutes=15, clock=clock)
    uid, sid = uuid.uuid4(), uuid.uuid4()
    token, _ = svc.issue_access(uid, frozenset({Role.TRADER}), sid)
    claims = svc.decode_access(token)
    assert claims.user_id == uid and claims.roles == {Role.TRADER} and claims.session_id == sid
    with pytest.raises(TokenError, match="wrong token type"):
        svc.decode_mfa(token)
    clock.now += timedelta(minutes=15)
    with pytest.raises(TokenError, match="expired"):
        svc.decode_access(token)


def test_tokens_signed_with_another_key_are_refused() -> None:
    clock = Clock()
    a = TokenService("a" * 40, 15, clock)
    b = TokenService("b" * 40, 15, clock)
    token, _ = a.issue_access(uuid.uuid4(), frozenset({Role.ADMIN}), uuid.uuid4())
    with pytest.raises(TokenError, match="invalid"):
        b.decode_access(token)
    with pytest.raises(ValueError):
        TokenService("short", 15, clock)

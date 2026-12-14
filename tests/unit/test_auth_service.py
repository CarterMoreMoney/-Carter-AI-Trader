from __future__ import annotations

import pytest

from carter.audit.log import verify_chain
from carter.security.auth import AuthenticationFailed
from carter.security.rbac import Role
from tests.support import PASSWORD, build_world


def test_full_sign_in_flow_and_audit_trail() -> None:
    w = build_world()
    admin = w.enrol("Admin@Example.com", Role.ADMIN)
    assert admin.user.email == "admin@example.com"
    assert admin.user.totp_secret_enc is not None
    assert admin.totp_secret.encode() not in admin.user.totp_secret_enc  # stored encrypted
    pair = w.sign_in(admin)
    principal = w.auth.authenticate(pair.access_token)
    assert principal.email == "admin@example.com" and principal.roles == {Role.ADMIN}
    assert w.actions() == ["user.created", "auth.password_ok", "auth.login_succeeded"]
    assert verify_chain(w.audit_store.events()).ok


def test_wrong_password_and_unknown_email_look_the_same() -> None:
    w = build_world()
    w.enrol("t@example.com", Role.TRADER)
    with pytest.raises(AuthenticationFailed) as a:
        w.auth.login_password("t@example.com", "wrong password here")
    with pytest.raises(AuthenticationFailed) as b:
        w.auth.login_password("nobody@example.com", PASSWORD)
    assert str(a.value) == str(b.value) == "sign-in failed"


def test_lockout_after_repeated_wrong_passwords() -> None:
    w = build_world()
    t = w.enrol("t@example.com", Role.TRADER)
    for _ in range(w.settings.login_max_failures):
        with pytest.raises(AuthenticationFailed):
            w.auth.login_password("t@example.com", "wrong password here")
    # Even the right password is refused while locked.
    with pytest.raises(AuthenticationFailed):
        w.auth.login_password("t@example.com", PASSWORD)
    assert "auth.account_locked" in w.actions()
    locked = [e for e in w.audit_store.events() if e.action == "auth.account_locked"][0]
    assert locked.details["alert"] is True
    w.clock.advance(minutes=w.settings.login_lockout_minutes + 1)
    assert w.sign_in(t).access_token


def test_wrong_codes_lock_the_account_and_codes_cannot_be_replayed() -> None:
    w = build_world()
    t = w.enrol("t@example.com", Role.TRADER)
    mfa = w.auth.login_password("t@example.com", PASSWORD)
    for _ in range(w.settings.totp_max_failures):
        with pytest.raises(AuthenticationFailed):
            w.auth.verify_totp(mfa, "000000")
    with pytest.raises(AuthenticationFailed):
        w.auth.verify_totp(mfa, w.code(t))
    assert "auth.account_locked" in w.actions()

    w2 = build_world()
    t2 = w2.enrol("t@example.com", Role.TRADER)
    code = w2.code(t2)
    w2.auth.verify_totp(w2.auth.login_password("t@example.com", PASSWORD), code)
    with pytest.raises(AuthenticationFailed):  # same code, same step: replay
        w2.auth.verify_totp(w2.auth.login_password("t@example.com", PASSWORD), code)


def test_mfa_token_expires() -> None:
    w = build_world()
    t = w.enrol("t@example.com", Role.TRADER)
    mfa = w.auth.login_password("t@example.com", PASSWORD)
    w.clock.advance(minutes=6)
    with pytest.raises(AuthenticationFailed):
        w.auth.verify_totp(mfa, w.code(t))


def test_refresh_rotates_and_reuse_ends_the_session() -> None:
    w = build_world()
    t = w.enrol("t@example.com", Role.TRADER)
    first = w.sign_in(t)
    second = w.auth.refresh(first.refresh_token)
    assert second.refresh_token != first.refresh_token
    w.auth.authenticate(second.access_token)
    # The old refresh token is replayed (e.g. stolen): the whole session is revoked.
    with pytest.raises(AuthenticationFailed):
        w.auth.refresh(first.refresh_token)
    with pytest.raises(AuthenticationFailed):
        w.auth.refresh(second.refresh_token)
    with pytest.raises(AuthenticationFailed):
        w.auth.authenticate(second.access_token)
    reuse = [e for e in w.audit_store.events() if e.action == "auth.refresh_reuse_detected"]
    assert reuse and reuse[0].details["alert"] is True


def test_logout_ends_access_immediately() -> None:
    w = build_world()
    t = w.enrol("t@example.com", Role.TRADER)
    pair = w.sign_in(t)
    w.auth.logout(pair.refresh_token)
    with pytest.raises(AuthenticationFailed):
        w.auth.authenticate(pair.access_token)


def test_access_token_expires_after_15_minutes() -> None:
    w = build_world()
    t = w.enrol("t@example.com", Role.TRADER)
    pair = w.sign_in(t)
    w.clock.advance(minutes=15)
    with pytest.raises(AuthenticationFailed):
        w.auth.authenticate(pair.access_token)
    assert w.auth.authenticate(w.auth.refresh(pair.refresh_token).access_token)


def test_new_device_raises_an_alert() -> None:
    w = build_world()
    t = w.enrol("t@example.com", Role.TRADER)
    w.sign_in(t, device="ipad")
    w.sign_in(t, device="ipad")
    w.sign_in(t, device="unknown-laptop")
    logins = [e for e in w.audit_store.events() if e.action == "auth.login_succeeded"]
    assert [e.details["alert"] for e in logins] == [True, False, True]


def test_role_removal_takes_effect_on_next_request() -> None:
    from dataclasses import replace

    w = build_world()
    t = w.enrol("t@example.com", Role.ADMIN)
    pair = w.sign_in(t)
    w.users.save(replace(w.users.get(t.user.id), roles=frozenset({Role.VIEWER})))  # type: ignore[arg-type]
    assert w.auth.authenticate(pair.access_token).roles == {Role.VIEWER}

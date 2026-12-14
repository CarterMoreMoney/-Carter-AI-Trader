"""API tests. They need FastAPI and httpx, installed in Codespaces and CI."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.api

# A plain import on purpose: if FastAPI is missing, these tests error instead of skipping.
from fastapi import testclient as fastapi_testclient  # noqa: E402

from carter.api.app import Services, create_app  # noqa: E402
from carter.security.rbac import Role  # noqa: E402
from tests.support import PASSWORD, World, build_world  # noqa: E402


def _client(w: World):  # type: ignore[no-untyped-def]
    services = Services(auth=w.auth, trading=w.trading, audit_events=w.audit_store.events)
    return fastapi_testclient.TestClient(create_app(services))


def _login(w: World, client, email: str, role: Role) -> dict[str, str]:  # type: ignore[no-untyped-def]
    e = w.enrol(email, role)
    r = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200
    r = client.post("/api/v1/auth/totp", json={"mfa_token": r.json()["mfa_token"],
                                               "code": w.code(e), "device": "ipad"})
    assert r.status_code == 200
    w.clock.advance(seconds=31)
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health_is_public_and_says_little() -> None:
    w = build_world()
    assert _client(w).get("/health").json() == {"status": "ok"}


def test_protected_routes_need_a_token() -> None:
    client = _client(build_world())
    assert client.get("/api/v1/me").status_code == 401
    assert client.get("/api/v1/trading/state",
                      headers={"Authorization": "Bearer junk"}).status_code == 401


def test_bad_password_is_401() -> None:
    w = build_world()
    w.enrol("a@example.com", Role.ADMIN)
    r = _client(w).post("/api/v1/auth/login", json={"email": "a@example.com",
                                                    "password": "wrong password!"})
    assert r.status_code == 401


def test_roles_over_http() -> None:
    w = build_world()
    client = _client(w)
    viewer = _login(w, client, "v@example.com", Role.VIEWER)
    trader = _login(w, client, "t@example.com", Role.TRADER)
    admin = _login(w, client, "a@example.com", Role.ADMIN)

    assert client.get("/api/v1/trading/state", headers=viewer).json()["mode"] == "SIMULATION"
    assert client.post("/api/v1/trading/kill-switch", headers=viewer,
                       json={"level": "HALT", "reason": "viewer"}).status_code == 403
    assert client.post("/api/v1/trading/kill-switch", headers=trader,
                       json={"level": "HALT", "reason": "test halt"}).json()["kill_switch"] == "HALT"
    assert client.post("/api/v1/trading/kill-switch/reset", headers=trader,
                       json={"reason": "trader reset"}).status_code == 403
    assert client.post("/api/v1/trading/kill-switch/reset", headers=admin,
                       json={"reason": "admin reset"}).json()["kill_switch"] == "OFF"
    assert client.get("/api/v1/audit/verify", headers=trader).status_code == 403
    assert client.get("/api/v1/audit/verify", headers=admin).json()["ok"] is True


def test_live_and_autotrade_are_refused_over_http() -> None:
    w = build_world()
    client = _client(w)
    admin = _login(w, client, "a@example.com", Role.ADMIN)
    r = client.put("/api/v1/trading/mode", headers=admin, json={"mode": "LIVE", "reason": "go live"})
    assert r.status_code == 409 and "LIVE" in r.json()["detail"]
    r = client.post("/api/v1/trading/autotrade", headers=admin,
                    json={"enabled": True, "reason": "start it"})
    assert r.status_code == 409
    r = client.put("/api/v1/trading/mode", headers=admin, json={"mode": "DEMO", "reason": "testing"})
    assert r.json()["mode"] == "DEMO"


def test_refresh_and_logout_over_http() -> None:
    w = build_world()
    client = _client(w)
    e = w.enrol("t@example.com", Role.TRADER)
    mfa = client.post("/api/v1/auth/login",
                      json={"email": "t@example.com", "password": PASSWORD}).json()["mfa_token"]
    tokens = client.post("/api/v1/auth/totp", json={"mfa_token": mfa, "code": w.code(e)}).json()
    new = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert new.status_code == 200
    assert client.post("/api/v1/auth/logout",
                       json={"refresh_token": new.json()["refresh_token"]}).status_code == 204
    headers = {"Authorization": f"Bearer {new.json()['access_token']}"}
    assert client.get("/api/v1/me", headers=headers).status_code == 401


def test_no_route_takes_hidden_query_or_body_parameters() -> None:
    """Regression guard: dependencies must resolve, never fall back to query fields."""
    from fastapi.routing import APIRoute

    app = create_app(Services(auth=build_world().auth, trading=build_world().trading,
                              audit_events=lambda: []))
    for route in app.routes:
        if isinstance(route, APIRoute):
            names = [p.name for p in route.dependant.query_params]
            assert names == [], f"{route.path} expects query parameters {names}"


def test_missing_and_malformed_auth_are_401_on_every_protected_route() -> None:
    client = _client(build_world())
    calls = [
        ("get", "/api/v1/me", None),
        ("get", "/api/v1/trading/state", None),
        ("put", "/api/v1/trading/mode", {"mode": "DEMO", "reason": "testing"}),
        ("post", "/api/v1/trading/autotrade", {"enabled": False, "reason": "testing"}),
        ("post", "/api/v1/trading/kill-switch", {"level": "HALT", "reason": "testing"}),
        ("post", "/api/v1/trading/kill-switch/reset", {"reason": "testing"}),
        ("get", "/api/v1/audit/verify", None),
    ]
    for method, path, body in calls:
        for headers in ({}, {"Authorization": "Bearer not-a-token"}, {"Authorization": "Basic x"}):
            kwargs = {"headers": headers} | ({"json": body} if body else {})
            r = getattr(client, method)(path, **kwargs)
            assert r.status_code == 401, (method, path, headers, r.status_code, r.text)

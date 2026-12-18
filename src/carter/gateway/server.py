"""The MT5 gateway's HTTP interface: read-only, localhost-only, signed requests.

Phase 2 exposes no endpoint that can place, change or close an order. Every
request except ``/health`` must carry a valid HMAC signature (see signing.py).
Run it bound to 127.0.0.1 only; the Windows firewall blocks it from outside too.
"""

import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from carter.broker.models import BrokerUnavailable, Side
from carter.gateway.mt5_adapter import Mt5Adapter, RealAccountRefused, UnknownMt5Code
from carter.gateway.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, SignatureError, verify
from carter.gateway.wire import to_json

MAX_HISTORY_DAYS = 370


def create_gateway_app(
    adapter: Mt5Adapter, key: str, clock: Callable[[], float] = time.time
) -> FastAPI:
    app = FastAPI(title="Carter MT5 Gateway (read-only)", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.middleware("http")
    async def require_signature(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path != "/health":
            path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            body = await request.body()
            try:
                verify(key, request.method, path, request.headers.get(TIMESTAMP_HEADER),
                       request.headers.get(SIGNATURE_HEADER), body, clock())
            except SignatureError as exc:
                return JSONResponse({"error": "unauthorised", "detail": str(exc)}, status_code=401)
        try:
            return await call_next(request)
        except RealAccountRefused as exc:
            return JSONResponse({"error": "real_account_refused", "detail": str(exc)},
                                status_code=403)
        except BrokerUnavailable as exc:
            return JSONResponse({"error": "mt5_unavailable", "detail": str(exc)}, status_code=503)
        except UnknownMt5Code as exc:
            return JSONResponse({"error": "unknown_mt5_code", "detail": str(exc)},
                                status_code=502)

    def _decimal(value: str, name: str) -> Decimal:
        try:
            return Decimal(value)
        except InvalidOperation:
            raise HTTPException(422, f"{name} must be a decimal number") from None

    def _time(value: str, name: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise HTTPException(422, f"{name} must be an ISO 8601 time") from None
        if parsed.tzinfo is None:
            raise HTTPException(422, f"{name} must include a time zone")
        return parsed

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/terminal")
    def terminal() -> Any:
        return to_json(adapter.terminal_status())

    @app.get("/account")
    def account() -> Any:
        return to_json(adapter.account_info())

    @app.get("/symbols")
    def symbols(group: str | None = None) -> Any:
        return to_json(adapter.symbols(group))

    @app.get("/symbols/{name}")
    def symbol(name: str) -> Any:
        return to_json(adapter.symbol_info(name))

    @app.get("/ticks/{name}")
    def tick(name: str) -> Any:
        return to_json(adapter.tick(name))

    @app.get("/positions")
    def positions(symbol: str | None = None) -> Any:
        return to_json(adapter.positions(symbol))

    @app.get("/deals")
    def deals(start: str, end: str) -> Any:
        lo, hi = _time(start, "start"), _time(end, "end")
        if hi <= lo or (hi - lo).days > MAX_HISTORY_DAYS:
            raise HTTPException(422, f"end must be after start, at most {MAX_HISTORY_DAYS} days")
        return to_json(adapter.history_deals(lo, hi))

    @app.get("/rates/{name}")
    def rates(name: str, timeframe: str, count: int, start: int = 0) -> Any:
        try:
            return to_json(adapter.rates(name, timeframe, count, start))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/calc/profit")
    def calc_profit(symbol: str, side: Side, volume: str, price_open: str,
                    price_close: str) -> Any:
        return {"profit": to_json(adapter.calc_profit(
            side, symbol, _decimal(volume, "volume"), _decimal(price_open, "price_open"),
            _decimal(price_close, "price_close")))}

    @app.get("/calc/margin")
    def calc_margin(symbol: str, side: Side, volume: str, price: str) -> Any:
        return {"margin": to_json(adapter.calc_margin(
            side, symbol, _decimal(volume, "volume"), _decimal(price, "price")))}

    return app

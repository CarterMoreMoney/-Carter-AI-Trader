"""Application settings with safe defaults.

Every default is the safest choice: SIMULATION mode, automated trading off,
real-money trading impossible. Settings come from environment variables with
the ``CARTER_`` prefix (see ``.env.example``).

Real-money (LIVE) trading is not supported anywhere in this codebase during the
current roadmap. ``LIVE_TRADING_SUPPORTED`` is a code constant, not a setting, so
no configuration file or environment variable can switch it on.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

# Code-level lock. Changing this requires a code change, review and a new release.
LIVE_TRADING_SUPPORTED = False

ENV_PREFIX = "CARTER_"

# MT5 magic numbers that mark Carter's own orders, one per strategy.
STRATEGY_MAGICS: dict[str, int] = {"scalping": 7001, "day": 7002, "swing": 7003}


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class TradingMode(StrEnum):
    SIMULATION = "SIMULATION"
    DEMO = "DEMO"
    LIVE = "LIVE"


class ConfigError(ValueError):
    """Raised when settings are unsafe or incomplete."""


class RiskDefaults(BaseModel):
    """Initial risk limits. Changing them later is an audited admin action."""

    model_config = ConfigDict(frozen=True)

    ledger_opening_capital: Decimal = Decimal("100.0000")
    risk_per_trade: Decimal = Decimal("0.005")
    daily_loss_limit: Decimal = Decimal("0.02")
    max_drawdown: Decimal = Decimal("0.10")
    max_open_positions: int = 2

    @field_validator("risk_per_trade", "daily_loss_limit", "max_drawdown")
    @classmethod
    def _fraction(cls, value: Decimal) -> Decimal:
        if not (Decimal("0") < value < Decimal("1")):
            raise ValueError("must be a fraction between 0 and 1")
        return value

    @model_validator(mode="after")
    def _ordering(self) -> RiskDefaults:
        if self.risk_per_trade > self.daily_loss_limit:
            raise ValueError("risk per trade cannot exceed the daily loss limit")
        if self.ledger_opening_capital <= 0:
            raise ValueError("ledger opening capital must be positive")
        return self


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: Environment = Environment.DEVELOPMENT
    trading_mode: TradingMode = TradingMode.SIMULATION
    autotrade_enabled: bool = False
    allow_live_trading: bool = False

    database_url: SecretStr | None = None
    jwt_signing_key: SecretStr | None = None
    data_encryption_key: SecretStr | None = None  # base64 32-byte key for TOTP secrets

    access_token_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_days: int = Field(default=14, ge=1, le=30)
    login_max_failures: int = Field(default=5, ge=3, le=10)
    login_lockout_minutes: int = Field(default=30, ge=5)
    totp_max_failures: int = Field(default=3, ge=1, le=10)

    risk: RiskDefaults = RiskDefaults()

    @model_validator(mode="after")
    def _safety(self) -> Settings:
        if self.trading_mode is TradingMode.LIVE or self.allow_live_trading:
            if not LIVE_TRADING_SUPPORTED:
                raise ConfigError(
                    "LIVE trading is disabled in code for this roadmap; "
                    "use SIMULATION or DEMO"
                )
        if self.autotrade_enabled:
            # Phase 1 has no engine; automated demo trading stays off until
            # its gate is passed (Phase 4 at the earliest) and you approve it.
            raise ConfigError("automated trading cannot be enabled in this release")
        if self.environment is Environment.PRODUCTION:
            missing = [
                name
                for name in ("database_url", "jwt_signing_key", "data_encryption_key")
                if getattr(self, name) is None
            ]
            if missing:
                raise ConfigError(f"production requires: {', '.join(missing)}")
            key = self.jwt_signing_key
            if key is not None and len(key.get_secret_value()) < 32:
                raise ConfigError("jwt_signing_key must be at least 32 characters")
        return self


_NESTED = {"risk"}


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build settings from ``CARTER_*`` variables (defaults to ``os.environ``)."""
    source = os.environ if env is None else env
    values: dict[str, Any] = {}
    risk: dict[str, Any] = {}
    for raw_key, raw_value in source.items():
        if not raw_key.startswith(ENV_PREFIX):
            continue
        key = raw_key[len(ENV_PREFIX) :].lower()
        if key.startswith("risk__"):
            risk[key[len("risk__") :]] = raw_value
        elif key not in _NESTED:
            values[key] = raw_value
    try:
        if risk:
            values["risk"] = RiskDefaults(**risk)
        return Settings(**values)
    except ConfigError:
        raise
    except ValueError as exc:  # pydantic.ValidationError is a ValueError
        # A ConfigError raised inside a validator arrives wrapped; surface it plainly.
        raise ConfigError(str(exc)) from exc

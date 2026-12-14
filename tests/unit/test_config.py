from decimal import Decimal

import pytest

from carter.config import (
    LIVE_TRADING_SUPPORTED,
    ConfigError,
    Environment,
    TradingMode,
    load_settings,
)


def test_defaults_are_safe() -> None:
    s = load_settings({})
    assert s.trading_mode is TradingMode.SIMULATION
    assert s.autotrade_enabled is False
    assert s.allow_live_trading is False
    assert s.risk.ledger_opening_capital == Decimal("100.0000")
    assert s.risk.risk_per_trade == Decimal("0.005")
    assert s.risk.daily_loss_limit == Decimal("0.02")


def test_live_is_locked_in_code() -> None:
    assert LIVE_TRADING_SUPPORTED is False


@pytest.mark.parametrize(
    "env",
    [
        {"CARTER_TRADING_MODE": "LIVE"},
        {"CARTER_ALLOW_LIVE_TRADING": "true"},
        {"CARTER_TRADING_MODE": "LIVE", "CARTER_ALLOW_LIVE_TRADING": "true"},
    ],
)
def test_live_cannot_be_enabled_by_configuration(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="LIVE trading is disabled"):
        load_settings(env)


def test_autotrade_cannot_be_enabled_in_phase_1() -> None:
    with pytest.raises(ConfigError, match="automated trading"):
        load_settings({"CARTER_AUTOTRADE_ENABLED": "true"})


def test_demo_mode_is_allowed_but_autotrade_stays_off() -> None:
    s = load_settings({"CARTER_TRADING_MODE": "DEMO"})
    assert s.trading_mode is TradingMode.DEMO
    assert s.autotrade_enabled is False


def test_production_requires_secrets() -> None:
    with pytest.raises(ConfigError, match="production requires"):
        load_settings({"CARTER_ENVIRONMENT": "production"})


def test_production_rejects_short_signing_key() -> None:
    with pytest.raises(ConfigError, match="at least 32"):
        load_settings(
            {
                "CARTER_ENVIRONMENT": "production",
                "CARTER_DATABASE_URL": "postgresql://x",
                "CARTER_JWT_SIGNING_KEY": "short",
                "CARTER_DATA_ENCRYPTION_KEY": "k",
            }
        )


def test_secrets_are_hidden_in_repr() -> None:
    s = load_settings({"CARTER_JWT_SIGNING_KEY": "x" * 40, "CARTER_ENVIRONMENT": "test"})
    assert "xxxx" not in repr(s)
    assert s.environment is Environment.TEST


def test_unknown_settings_are_rejected() -> None:
    with pytest.raises(ConfigError):
        load_settings({"CARTER_SOMETHING_ELSE": "1"})


def test_risk_limits_are_validated() -> None:
    with pytest.raises(ConfigError):
        load_settings({"CARTER_RISK__RISK_PER_TRADE": "0.05", "CARTER_RISK__DAILY_LOSS_LIMIT": "0.02"})
    s = load_settings({"CARTER_RISK__RISK_PER_TRADE": "0.004"})
    assert s.risk.risk_per_trade == Decimal("0.004")

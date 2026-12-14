"""Placeholder symbol specifications for simulation and tests.

These are ASSUMED standard values (100,000-unit FX lots, 100-ounce gold lots,
minimum 0.01 lots). They are NOT verified Deriv values. Phase 2 reads the real
specifications from the Deriv MT5 demo account and replaces these.
"""

from __future__ import annotations

from decimal import Decimal as D

from carter.broker.models import SymbolSpec

PLACEHOLDER_SPECS: dict[str, SymbolSpec] = {
    "EURUSD": SymbolSpec("EURUSD", "EUR", "USD", "EUR", 5, D("0.00001"), D("100000"),
                         D("0.01"), D("0.01"), D("50")),
    "GBPUSD": SymbolSpec("GBPUSD", "GBP", "USD", "GBP", 5, D("0.00001"), D("100000"),
                         D("0.01"), D("0.01"), D("50")),
    "USDJPY": SymbolSpec("USDJPY", "USD", "JPY", "USD", 3, D("0.001"), D("100000"),
                         D("0.01"), D("0.01"), D("50")),
    "XAUUSD": SymbolSpec("XAUUSD", "XAU", "USD", "XAU", 2, D("0.01"), D("100"),
                         D("0.01"), D("0.01"), D("50")),
}

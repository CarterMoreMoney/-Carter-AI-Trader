"""Find Carter's instruments on the broker and check each one before use.

Nothing about a broker's symbols is assumed. Each wanted instrument is matched
by its base and profit currencies (not by name alone), then checked:

- it is fully tradable and selectable, with a fresh price;
- its contract data is self-consistent (a cross-check against MT5's own
  profit calculation);
- at the current ledger, a minimum-lot trade leaves room for a stop of at
  least twice the current spread inside the 0.5% risk budget.

The result is a report for a person to approve. Approval binds to a hash of
the symbol's stable contract fields, so a later change requires re-approval.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum
from typing import Protocol

from carter.broker.models import BrokerError, Side, Tick
from carter.gateway.models import SymbolInfo, SymbolTradeMode
from carter.gateway.wire import to_json


@dataclass(frozen=True)
class Wanted:
    canonical: str
    base: str
    profit: str


WANTED: tuple[Wanted, ...] = (
    Wanted("EURUSD", "EUR", "USD"),
    Wanted("GBPUSD", "GBP", "USD"),
    Wanted("USDJPY", "USD", "JPY"),
    Wanted("USDCHF", "USD", "CHF"),
    Wanted("AUDUSD", "AUD", "USD"),
    Wanted("USDCAD", "USD", "CAD"),
    Wanted("NZDUSD", "NZD", "USD"),
    Wanted("XAUUSD", "XAU", "USD"),
)

# Fields that define the contract. Tick value (moves with exchange rates) and
# swap rates (change often) are deliberately excluded from the approval hash.
STABLE_FIELDS = (
    "name", "digits", "point", "tick_size", "contract_size", "volume_min", "volume_step",
    "volume_max", "stops_level_points", "freeze_level_points", "currency_base",
    "currency_profit", "currency_margin", "trade_mode", "filling_mode", "swap_mode",
)

MAX_TICK_AGE_SECONDS = 60
CROSS_CHECK_TOLERANCE = Decimal("0.02")
SPREAD_SHARE_LIMIT = Decimal("0.30")
SLIPPAGE_POINTS = 2


class Verdict(StrEnum):
    OK = "OK"
    WARNING = "WARNING"  # usable after a person reads the warnings
    REJECT = "REJECT"


class SymbolSource(Protocol):
    """Satisfied by both Mt5Adapter (on the VPS) and GatewayClient (from the engine)."""

    def symbols(self, group: str | None = None) -> list[SymbolInfo]: ...
    def tick(self, symbol: str) -> Tick: ...
    def calc_profit(self, side: Side, symbol: str, volume: Decimal, price_open: Decimal,
                    price_close: Decimal) -> Decimal: ...


@dataclass(frozen=True)
class Feasibility:
    risk_budget: Decimal
    pip: Decimal
    loss_per_pip_min_lot: Decimal
    max_stop_pips: Decimal  # widest stop (from the fill) a minimum lot allows
    spread_pips: Decimal
    spread_cost_min_lot: Decimal
    spread_share_of_budget: Decimal


@dataclass(frozen=True)
class SymbolReport:
    canonical: str
    broker_name: str | None
    verdict: Verdict
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: SymbolInfo | None = None
    spec_hash: str | None = None
    feasibility: Feasibility | None = None
    feasibility_at_95: Feasibility | None = None
    cross_check_difference: Decimal | None = None


def spec_hash(info: SymbolInfo) -> str:
    data = to_json(info)
    stable = {k: data[k] for k in STABLE_FIELDS}
    blob = json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def spec_differences(old: SymbolInfo, new: SymbolInfo) -> list[str]:
    a, b = to_json(old), to_json(new)
    return [f"{k}: {a[k]} -> {b[k]}" for k in STABLE_FIELDS if a[k] != b[k]]


def pip_size(info: SymbolInfo) -> Decimal:
    """A pip is 10 points on 5- and 3-digit FX quotes and 2-digit metals."""
    return info.point * 10 if info.digits in (2, 3, 5) else info.point


def _money_per_price_unit(info: SymbolInfo, volume: Decimal) -> Decimal:
    return info.tick_value_loss / info.tick_size * volume


def feasibility(info: SymbolInfo, tick: Tick, ledger: Decimal,
                risk_fraction: Decimal) -> Feasibility:
    budget = (ledger * risk_fraction).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    per_unit = _money_per_price_unit(info, info.volume_min)
    pip = pip_size(info)
    slippage_cost = per_unit * info.point * SLIPPAGE_POINTS
    room = max(budget - slippage_cost, Decimal("0"))
    max_distance = room / per_unit if per_unit > 0 else Decimal("0")
    spread_cost = per_unit * tick.spread
    return Feasibility(
        risk_budget=budget,
        pip=pip,
        loss_per_pip_min_lot=(per_unit * pip).quantize(Decimal("0.0001")),
        max_stop_pips=(max_distance / pip).quantize(Decimal("0.1"), rounding=ROUND_DOWN),
        spread_pips=(tick.spread / pip).quantize(Decimal("0.1")),
        spread_cost_min_lot=spread_cost.quantize(Decimal("0.0001")),
        spread_share_of_budget=(spread_cost / budget).quantize(Decimal("0.001"))
        if budget > 0 else Decimal("1"),
    )


def _match(wanted: Wanted, symbols: Sequence[SymbolInfo],
           suffix: str) -> tuple[SymbolInfo | None, list[str]]:
    same_currencies = [s for s in symbols
                       if s.currency_base == wanted.base and s.currency_profit == wanted.profit]
    if not same_currencies:
        return None, [f"no symbol with base {wanted.base} and profit currency {wanted.profit}"]
    exact = [s for s in same_currencies if s.name == wanted.canonical + suffix]
    if len(exact) == 1:
        return exact[0], []
    names = ", ".join(sorted(s.name for s in same_currencies))
    return None, [f"no unambiguous match for {wanted.canonical + suffix!r}; candidates: {names}"]


def verify_symbols(
    source: SymbolSource,
    *,
    now: datetime,
    ledger: Decimal = Decimal("100"),
    risk_fraction: Decimal = Decimal("0.005"),
    name_suffix: str = "",
    wanted: Sequence[Wanted] = WANTED,
) -> list[SymbolReport]:
    """``name_suffix`` is the account type's symbol suffix ("" Standard, ".0" Zero Spread)."""
    catalogue = source.symbols()
    reports: list[SymbolReport] = []
    for w in wanted:
        info, issues = _match(w, catalogue, name_suffix)
        if info is None:
            reports.append(SymbolReport(w.canonical, None, Verdict.REJECT, issues))
            continue
        warnings: list[str] = []
        if info.trade_mode is not SymbolTradeMode.FULL:
            issues.append(f"trade mode is {info.trade_mode.value}, not FULL")
        if not info.visible:
            warnings.append("not in Market Watch; it will be selected before use")
        if info.stops_level_points > 0:
            warnings.append(f"broker minimum stop distance is {info.stops_level_points} points")
        try:
            tick = source.tick(info.name)
        except BrokerError as exc:
            issues.append(f"no price available: {exc}")
            reports.append(SymbolReport(w.canonical, info.name, Verdict.REJECT, issues, warnings,
                                        info, spec_hash(info)))
            continue
        age = (now - tick.time).total_seconds()
        if age > MAX_TICK_AGE_SECONDS:
            warnings.append(f"last price is {int(age)} s old (market closed or feed stalled)")

        feas = feasibility(info, tick, ledger, risk_fraction)
        feas95 = feasibility(info, tick, ledger * Decimal("0.95"), risk_fraction)
        if feas.max_stop_pips * feas.pip < 2 * tick.spread:
            issues.append(
                f"untradeable at a ${ledger} ledger: a minimum lot allows a stop of only "
                f"{feas.max_stop_pips} pips, less than twice the {feas.spread_pips}-pip spread"
            )
        elif feas.spread_share_of_budget > SPREAD_SHARE_LIMIT:
            warnings.append(
                f"spread uses {feas.spread_share_of_budget:.0%} of the risk budget "
                f"(limit {SPREAD_SHARE_LIMIT:.0%}); trades will often be refused"
            )

        # Cross-check the contract data against MT5's own profit calculation.
        move = pip_size(info) * 10
        expected = -_money_per_price_unit(info, info.volume_min) * move
        actual = source.calc_profit(Side.BUY, info.name, info.volume_min, tick.ask,
                                    tick.ask - move)
        diff = abs(actual - expected) / abs(expected) if expected else Decimal("1")
        if diff > CROSS_CHECK_TOLERANCE:
            issues.append(
                f"contract data disagrees with MT5's profit calculation by {diff:.1%} "
                f"({expected:.4f} vs {actual})"
            )

        verdict = Verdict.REJECT if issues else (Verdict.WARNING if warnings else Verdict.OK)
        reports.append(SymbolReport(w.canonical, info.name, verdict, issues, warnings, info,
                                    spec_hash(info), feas, feas95,
                                    diff.quantize(Decimal("0.0001"))))
    return reports

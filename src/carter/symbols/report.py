"""Render the symbol verification report as Markdown for a person to review."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from carter.symbols.verify import SymbolReport, Verdict


def render_markdown(reports: Sequence[SymbolReport], *, account: str, generated_at: datetime,
                    ledger: Decimal) -> str:
    counts = {v: sum(r.verdict is v for r in reports) for v in Verdict}
    lines = [
        "# Carter symbol verification report",
        "",
        f"Account: {account}  ",
        f"Generated: {generated_at.isoformat()}  ",
        f"Ledger for feasibility: ${ledger} (0.5% risk = ${(ledger * Decimal('0.005')):.4f})",
        "",
        f"**{counts[Verdict.OK]} OK, {counts[Verdict.WARNING]} with warnings, "
        f"{counts[Verdict.REJECT]} rejected.** Rejected symbols cannot be approved.",
        "",
        "| Instrument | Broker name | Verdict | Min lot | Loss per pip at min lot | "
        "Widest stop at $100 | at $95 | Spread | Spread share of budget |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in reports:
        f, f95, info = r.feasibility, r.feasibility_at_95, r.info
        if f is None or f95 is None or info is None:
            lines.append(f"| {r.canonical} | {r.broker_name or '-'} | {r.verdict.value} | "
                         "- | - | - | - | - | - |")
            continue
        lines.append(
            f"| {r.canonical} | {r.broker_name} | {r.verdict.value} | {info.volume_min} | "
            f"${f.loss_per_pip_min_lot} | {f.max_stop_pips} pips | {f95.max_stop_pips} pips | "
            f"{f.spread_pips} pips | {f.spread_share_of_budget:.0%} |"
        )
    lines += ["", "## Details", ""]
    for r in reports:
        lines.append(f"### {r.canonical}: {r.verdict.value}")
        if r.info is not None:
            i = r.info
            lines.append(
                f"- Contract: {i.contract_size} units, digits {i.digits}, tick {i.tick_size}, "
                f"volume {i.volume_min}-{i.volume_max} step {i.volume_step}, "
                f"currencies {i.currency_base}/{i.currency_profit}, margin {i.currency_margin}"
            )
            lines.append(f"- Fingerprint: `{r.spec_hash}`")
        if r.cross_check_difference is not None:
            lines.append(f"- Profit cross-check difference: {r.cross_check_difference:.2%}")
        lines += [f"- Problem: {p}" for p in r.issues]
        lines += [f"- Warning: {w}" for w in r.warnings]
        if not r.issues and not r.warnings:
            lines.append("- No problems found.")
        lines.append("")
    lines.append("Widest stop is measured from the fill price, so it already includes the "
                 "spread paid at entry. It assumes a 2-point slippage allowance.")
    return "\n".join(lines) + "\n"

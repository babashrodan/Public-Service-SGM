"""Policy engine every order passes through before it reaches a venue.

Defaults are deliberately strict: paper trading, no leverage, no single
position above 25% of the fund, and a human must approve anything live.
Loosening them is a decision for the fund manager, written into policy.json.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import List

from .connectors.base import Order
from .fund import Fund


@dataclass
class Policy:
    live_trading: bool = False
    kill_switch: bool = False
    max_position_pct: float = 0.25
    max_asset_class_pct: dict = field(default_factory=lambda: {"crypto": 0.60, "equity": 0.90})
    max_leverage: float = 1.0          # gross assets / NAV; 2.0 is the Reg T ceiling for US stocks
    max_order_notional: float = 25_000.0
    min_cash_pct: float = 0.02
    approval_above_notional: float = 0.0   # 0 = every live order needs a human
    allowed_venues: List[str] = field(default_factory=lambda: ["paper", "alpaca", "coinbase", "kraken", "binanceus"])
    blocked_symbols: List[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: str) -> "Policy":
        with open(path) as f:
            return cls(**json.load(f))

    def save(self, path: str) -> None:
        with open(path, "w") as f:
            json.dump(asdict(self), f, indent=2)


@dataclass
class Decision:
    allowed: bool
    needs_approval: bool
    reasons: List[str]

    def as_dict(self) -> dict:
        return asdict(self)


def check(order: Order, fund: Fund, policy: Policy, price: float) -> Decision:
    reasons: List[str] = []
    notional = abs(order.qty) * price
    signed = order.qty if order.side == "buy" else -order.qty

    if policy.kill_switch:
        reasons.append("kill switch is on")
    if order.venue != "paper" and not policy.live_trading:
        reasons.append(f"live trading is off; venue '{order.venue}' refused (use paper)")
    if order.venue not in policy.allowed_venues:
        reasons.append(f"venue '{order.venue}' not allowed")
    if order.symbol in policy.blocked_symbols:
        reasons.append(f"{order.symbol} is blocked")
    if notional > policy.max_order_notional:
        reasons.append(f"order notional {notional:,.0f} exceeds max {policy.max_order_notional:,.0f}")

    nav = fund.nav
    if nav <= 0:
        reasons.append("fund NAV is not positive")
    else:
        held = fund.positions.get(order.symbol)
        new_value = ((held.qty if held else 0.0) + signed) * price
        if new_value / nav > policy.max_position_pct + 1e-9:
            reasons.append(f"{order.symbol} would be {new_value / nav:.1%} of NAV (max {policy.max_position_pct:.0%})")
        cls_cap = policy.max_asset_class_pct.get(order.asset_class)
        if cls_cap is not None and signed > 0:
            cls_value = sum(p.value for p in fund.positions.values() if p.asset_class == order.asset_class)
            if (cls_value + notional) / nav > cls_cap + 1e-9:
                reasons.append(f"{order.asset_class} would exceed {cls_cap:.0%} of NAV")
        cash_after = fund.cash - signed * price
        shortfall = max(0.0, -cash_after) - max(0.0, -fund.cash)
        if shortfall > 0:
            lev = (fund.gross_assets + shortfall) / nav
            if lev > policy.max_leverage + 1e-9:
                reasons.append(f"needs {shortfall:,.0f} of borrowing: leverage {lev:.2f}x over max {policy.max_leverage:.2f}x")
        elif signed > 0 and cash_after / nav < policy.min_cash_pct:
            reasons.append(f"cash would fall below {policy.min_cash_pct:.0%} reserve")

    live = order.venue != "paper"
    needs_approval = live and notional > policy.approval_above_notional
    return Decision(allowed=not reasons, needs_approval=needs_approval, reasons=reasons)

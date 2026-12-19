"""The Kinematic Rebalancer: research signals in, guarded orders out.

1. Orion scores lean the target weights toward healthier assets (and zero
   out anything that fails the Systemic check).
2. Each asset's logistic-map regime scales how much of it the fund may hold;
   the remainder waits in cash.
3. The fund rotates from its current allocation toward that target along the
   great circle, at most `max_step_rad` per run.
4. The step becomes orders (sells first, so buys are funded), and every order
   is checked against the Policy before anything executes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import kinematics
from .chaos import Regime
from .connectors.base import Broker, Order
from .fund import Fund
from .guardrails import Decision, Policy, check
from .orion import OrionResult, tilt_targets


@dataclass
class PlannedOrder:
    order: Order
    price: float
    decision: Decision

    def as_dict(self) -> dict:
        return {**self.order.as_dict(), "price": self.price, "notional": round(self.order.qty * self.price, 2),
                **self.decision.as_dict()}


@dataclass
class Plan:
    current: Dict[str, float]
    target: Dict[str, float]
    step: Dict[str, float]
    drift_rad: float
    steps_remaining: int
    orders: List[PlannedOrder] = field(default_factory=list)

    def as_dict(self) -> dict:
        r = lambda d: {k: round(v, 4) for k, v in sorted(d.items())}
        return {"current": r(self.current), "target": r(self.target), "next_step": r(self.step),
                "drift_rad": round(self.drift_rad, 4), "drift_deg": round(self.drift_rad * 57.2958, 2),
                "steps_remaining": self.steps_remaining, "orders": [o.as_dict() for o in self.orders]}


def effective_target(fund: Fund, regimes: Optional[Dict[str, Regime]] = None,
                     orion: Optional[Dict[str, OrionResult]] = None) -> Dict[str, float]:
    target = dict(fund.targets) or {"CASH": 1.0}
    target.setdefault("CASH", 0.0)
    if orion:
        cash = target.pop("CASH")
        risk_total = 1 - cash
        tilted = tilt_targets(target, orion)
        target = {k: v * risk_total for k, v in tilted.items()}
        target["CASH"] = cash
    if regimes:
        out = {}
        for k, w in target.items():
            out[k] = w * regimes[k].exposure if (k in regimes and k != "CASH") else w
        out["CASH"] = 0.0
        out["CASH"] = max(0.0, 1 - sum(out.values()))
        target = out
    return target


def plan(fund: Fund, prices: Dict[str, float], policy: Policy, venue="paper",
         regimes: Optional[Dict[str, Regime]] = None, orion: Optional[Dict[str, OrionResult]] = None,
         max_step_rad: float = 0.08, min_notional: float = 10.0, hold=()) -> Plan:
    """`hold`: symbols to leave untouched this run (e.g. a bond held to maturity
    after its market has closed); no orders are generated for them."""
    fund.mark(prices)
    current = fund.weights() or {"CASH": 1.0}
    target = effective_target(fund, regimes, orion)
    path = kinematics.rebalance_path(current, target, max_step_rad)
    step = path[0]
    gross = fund.gross_assets
    out = Plan(current, target, step, kinematics.angle(current, target), len(path))

    deltas = []
    for sym, w in step.items():
        if sym == "CASH" or sym in hold:
            continue
        px = prices.get(sym) or (fund.positions[sym].last_price if sym in fund.positions else None)
        if not px:
            raise ValueError(f"no price for {sym}")
        have = fund.positions[sym].value if sym in fund.positions else 0.0
        delta_value = w * gross - have
        if abs(delta_value) >= min_notional:
            deltas.append((sym, delta_value, px))

    # Sells before buys; check each order against the fund as it will be after earlier ones.
    shadow = Fund.from_dict(fund.to_dict())
    for sym, dv, px in sorted(deltas, key=lambda d: d[1]):
        cls = fund.symbol_classes.get(sym, "crypto")
        v = venue(sym) if callable(venue) else venue
        order = Order(sym, "buy" if dv > 0 else "sell", round(abs(dv) / px, 8), cls, v)
        decision = check(order, shadow, policy, px)
        out.orders.append(PlannedOrder(order, px, decision))
        if decision.allowed:
            shadow.record_fill(sym, order.qty if order.side == "buy" else -order.qty, px, cls, v)
    return out


def execute(fund: Fund, the_plan: Plan, broker: Broker, approved: bool = False) -> List[dict]:
    """Send the allowed orders. Live orders that need approval are skipped unless approved=True."""
    results = []
    for po in the_plan.orders:
        if not po.decision.allowed:
            results.append({"symbol": po.order.symbol, "status": "blocked", "reasons": po.decision.reasons})
            continue
        if po.decision.needs_approval and not approved:
            results.append({"symbol": po.order.symbol, "status": "awaiting_approval"})
            continue
        try:
            fill = broker.place_order(po.order)
        except Exception as e:  # venue refused (slippage limit, liquidity...): nothing booked
            results.append({"symbol": po.order.symbol, "status": "failed", "reasons": [str(e)[:200]]})
            continue
        q = fill.qty if fill.qty is not None else po.order.qty
        signed = q if po.order.side == "buy" else -q
        fund.record_fill(po.order.symbol, signed, fill.price, po.order.asset_class, broker.venue, fill.fee)
        results.append({"symbol": po.order.symbol, "status": "filled", "qty": signed, "price": fill.price,
                        "fee": round(fill.fee, 4), "venue_order_id": fill.venue_order_id,
                        "venue": broker.venue if not hasattr(broker, "venue_for") else broker.venue_for(po.order.symbol)})
    return results

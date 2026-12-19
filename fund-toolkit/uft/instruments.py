"""Pricing for the instruments traded on the exchange: bonds, bills, FX, loans.

Bond prices here are *dirty* (they include accrued interest), because that is
what changes hands on-chain: whoever holds the token when the issuer pays a
coupon receives all of it, so the price drops by the coupon on that day.
Yields use periodic compounding at the coupon frequency (annual for bills).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import List, Tuple

YEAR = 365 * 86_400


@dataclass
class BondTerms:
    symbol: str
    name: str
    issuer: str
    coupon: float            # annual, e.g. 0.0425
    freq: int                # coupons per year (1 for a zero-coupon bill)
    maturity: int            # unix seconds
    next_coupon: int         # unix seconds of the next unpaid coupon
    face: float = 100.0
    rating: str = "NR"
    kind: str = "sovereign"  # sovereign | corporate | high_yield | bill

    @property
    def period(self) -> int:
        return YEAR // self.freq

    def as_dict(self) -> dict:
        return asdict(self)


def cashflows(b: BondTerms, now: int) -> List[Tuple[float, float]]:
    """Remaining (years from now, amount per bond)."""
    out = []
    if b.coupon > 0:
        t = b.next_coupon
        while t <= b.maturity:
            if t >= now:
                out.append(((t - now) / YEAR, b.face * b.coupon / b.freq))
            t += b.period
    out.append((max(b.maturity - now, 0) / YEAR, b.face))
    return out


def price(b: BondTerms, y: float, now: int) -> float:
    f = b.freq
    return sum(cf / (1 + y / f) ** (f * t) for t, cf in cashflows(b, now))


def accrued(b: BondTerms, now: int) -> float:
    if b.coupon <= 0 or now >= b.maturity:
        return 0.0
    frac = 1 - max(b.next_coupon - now, 0) / b.period
    return b.face * b.coupon / b.freq * min(max(frac, 0.0), 1.0)


def ytm(b: BondTerms, dirty: float, now: int, lo: float = -0.05, hi: float = 2.0) -> float:
    """Yield that prices the bond at `dirty` (bisection; price falls as yield rises)."""
    if dirty <= 0:
        return float("nan")
    for _ in range(200):
        mid = (lo + hi) / 2
        if price(b, mid, now) > dirty:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def modified_duration(b: BondTerms, y: float, now: int) -> float:
    p = price(b, y, now)
    h = 1e-4
    return (price(b, y - h, now) - price(b, y + h, now)) / (2 * h * p)


def loan_due(principal: float, rate: float, seconds: float) -> float:
    """Simple interest, as CreditMarket.amountDue computes it."""
    return principal * (1 + rate * seconds / YEAR)


def ltv(due: float, collateral_qty: float, collateral_price: float) -> float:
    v = collateral_qty * collateral_price
    return math.inf if v <= 0 else due / v

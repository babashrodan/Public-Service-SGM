"""Fund ledger: unit-based NAV accounting with a 2-and-20 fee engine.

Built from the SGM Equity structure in the research ("management fee: 2%;
performance fee: 20%", Blackstone-style LP/GP partnership) and the
`BankAccount` / `Portfolio` classes in the HADES code base.

Every investor owns *units*. Money in buys units at the current NAV per unit,
money out sells units at the current NAV per unit, so nobody's share is
diluted by someone else's timing. Fees are charged against NAV, and the
performance fee only applies above a high-water mark.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

ASSET_CLASSES = ("crypto", "equity", "defi", "cash", "bond", "fx", "credit", "commodity", "other")
INITIAL_UNIT_PRICE = 100.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Position:
    symbol: str
    qty: float
    asset_class: str = "crypto"
    venue: str = "paper"
    last_price: float = 0.0

    @property
    def value(self) -> float:
        return self.qty * self.last_price


@dataclass
class Investor:
    investor_id: str
    name: str
    email: str = ""
    units: float = 0.0
    contributed: float = 0.0
    withdrawn: float = 0.0
    crm_contact_id: Optional[str] = None


@dataclass
class LedgerEntry:
    ts: str
    kind: str
    detail: dict


@dataclass
class Fund:
    name: str
    base_currency: str = "USD"
    management_fee: float = 0.02
    performance_fee: float = 0.20
    hurdle_rate: float = 0.0
    cash: float = 0.0
    borrowed: float = 0.0
    high_water_mark: float = INITIAL_UNIT_PRICE
    fees_paid: float = 0.0
    positions: Dict[str, Position] = field(default_factory=dict)
    investors: Dict[str, Investor] = field(default_factory=dict)
    targets: Dict[str, float] = field(default_factory=dict)
    symbol_classes: Dict[str, str] = field(default_factory=dict)
    ledger: List[LedgerEntry] = field(default_factory=list)
    created: str = field(default_factory=_now)

    # ------------------------------------------------------------------ NAV
    @property
    def total_units(self) -> float:
        return sum(i.units for i in self.investors.values())

    @property
    def gross_assets(self) -> float:
        return self.cash + sum(p.value for p in self.positions.values())

    @property
    def nav(self) -> float:
        return self.gross_assets - self.borrowed

    @property
    def nav_per_unit(self) -> float:
        units = self.total_units
        return self.nav / units if units > 0 else INITIAL_UNIT_PRICE

    @property
    def leverage(self) -> float:
        nav = self.nav
        return self.gross_assets / nav if nav > 0 else 0.0

    def weights(self, by: str = "symbol") -> Dict[str, float]:
        """Share of gross assets held in each symbol (or asset class), cash included."""
        gross = self.gross_assets
        if gross <= 0:
            return {}
        out: Dict[str, float] = {}
        for p in self.positions.values():
            key = p.symbol if by == "symbol" else p.asset_class
            out[key] = out.get(key, 0.0) + p.value / gross
        cash_key = "CASH" if by == "symbol" else "cash"
        out[cash_key] = out.get(cash_key, 0.0) + self.cash / gross
        return out

    def _log(self, kind: str, **detail) -> None:
        self.ledger.append(LedgerEntry(_now(), kind, detail))

    # ------------------------------------------------------------ investors
    def add_investor(self, investor_id: str, name: str, email: str = "") -> Investor:
        if investor_id in self.investors:
            raise ValueError(f"investor {investor_id} already exists")
        inv = Investor(investor_id, name, email)
        self.investors[investor_id] = inv
        self._log("investor_added", investor_id=investor_id, name=name)
        return inv

    def subscribe(self, investor_id: str, amount: float) -> float:
        """Investor puts cash in; returns the units issued."""
        if amount <= 0:
            raise ValueError("amount must be positive")
        inv = self.investors[investor_id]
        price = self.nav_per_unit
        units = amount / price
        inv.units += units
        inv.contributed += amount
        self.cash += amount
        self._log("subscription", investor_id=investor_id, amount=amount, units=units, unit_price=price)
        return units

    def redeem(self, investor_id: str, units: float) -> float:
        """Investor sells units back; returns cash paid. Needs enough cash on hand."""
        inv = self.investors[investor_id]
        if units <= 0 or units > inv.units + 1e-12:
            raise ValueError("invalid unit amount")
        price = self.nav_per_unit
        amount = units * price
        if amount > self.cash + 1e-9:
            raise ValueError(f"not enough cash ({self.cash:.2f}) to pay {amount:.2f}; sell assets first")
        inv.units -= units
        inv.withdrawn += amount
        self.cash -= amount
        self._log("redemption", investor_id=investor_id, amount=amount, units=units, unit_price=price)
        return amount

    def investor_value(self, investor_id: str) -> float:
        return self.investors[investor_id].units * self.nav_per_unit

    # --------------------------------------------------------------- trades
    def record_fill(self, symbol: str, qty: float, price: float, asset_class: str = "crypto",
                    venue: str = "paper", fee: float = 0.0) -> None:
        """Book an executed trade. qty > 0 buys, qty < 0 sells."""
        if asset_class not in ASSET_CLASSES:
            raise ValueError(f"asset_class must be one of {ASSET_CLASSES}")
        pos = self.positions.get(symbol) or Position(symbol, 0.0, asset_class, venue, price)
        if qty < 0 and -qty > pos.qty + 1e-12:
            raise ValueError(f"cannot sell {-qty} {symbol}; only {pos.qty} held")
        pos.qty += qty
        pos.last_price = price
        self.cash -= qty * price + fee
        self.positions[symbol] = pos
        if abs(pos.qty) < 1e-12:
            del self.positions[symbol]
        self._log("fill", symbol=symbol, qty=qty, price=price, venue=venue, fee=fee)

    def receive_income(self, symbol: str, amount: float, kind: str = "coupon") -> None:
        """Cash paid to the fund by something it holds (bond coupon, default recovery)."""
        self.cash += amount
        self._log("income", symbol=symbol, amount=amount, income_kind=kind)

    def mark(self, prices: Dict[str, float]) -> None:
        """Update last prices (mark-to-market)."""
        for sym, px in prices.items():
            if sym in self.positions:
                self.positions[sym].last_price = float(px)
        self._log("mark", prices=prices)

    def borrow(self, amount: float) -> None:
        self.borrowed += amount
        self.cash += amount
        self._log("borrow", amount=amount)

    def repay(self, amount: float) -> None:
        amount = min(amount, self.borrowed)
        self.borrowed -= amount
        self.cash -= amount
        self._log("repay", amount=amount)

    # ----------------------------------------------------------------- fees
    def accrue_management_fee(self, days: float) -> float:
        fee = self.nav * self.management_fee * days / 365.0
        self.cash -= fee
        self.fees_paid += fee
        self._log("management_fee", days=days, amount=fee)
        return fee

    def crystallize_performance_fee(self, period_years: float = 1.0) -> float:
        """Charge the performance fee on gains above the high-water mark (plus hurdle)."""
        npu = self.nav_per_unit
        threshold = self.high_water_mark * (1 + self.hurdle_rate) ** period_years
        fee = 0.0
        if npu > threshold and self.total_units > 0:
            fee = (npu - threshold) * self.performance_fee * self.total_units
            self.cash -= fee
            self.fees_paid += fee
        self.high_water_mark = max(self.high_water_mark, self.nav_per_unit)
        self._log("performance_fee", amount=fee, nav_per_unit=self.nav_per_unit, hwm=self.high_water_mark)
        return fee

    # --------------------------------------------------- proof-of-fund hash
    def attestation(self) -> dict:
        """A Merkle root over positions, cash and units: publish it on-chain so
        anyone holding the statement can prove the NAV they were shown."""
        leaves = [f"{p.symbol}|{p.qty:.12g}|{p.last_price:.12g}" for p in
                  sorted(self.positions.values(), key=lambda p: p.symbol)]
        leaves += [f"CASH|{self.cash:.12g}", f"DEBT|{self.borrowed:.12g}", f"UNITS|{self.total_units:.12g}"]
        root = merkle_root(leaves)
        return {"fund": self.name, "nav": round(self.nav, 2), "nav_per_unit": round(self.nav_per_unit, 6),
                "merkle_root": root, "leaves": leaves, "ts": _now()}

    # ---------------------------------------------------------- persistence
    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: str) -> None:
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def from_dict(cls, d: dict) -> "Fund":
        d = dict(d)
        d["positions"] = {k: Position(**v) for k, v in d.get("positions", {}).items()}
        d["investors"] = {k: Investor(**v) for k, v in d.get("investors", {}).items()}
        d["ledger"] = [LedgerEntry(**e) for e in d.get("ledger", [])]
        return cls(**d)

    @classmethod
    def load(cls, path: str) -> "Fund":
        with open(path) as f:
            return cls.from_dict(json.load(f))


def merkle_root(leaves: List[str]) -> str:
    level = [hashlib.sha256(x.encode()).digest() for x in leaves] or [hashlib.sha256(b"").digest()]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [hashlib.sha256(level[i] + level[i + 1]).digest() for i in range(0, len(level), 2)]
    return "0x" + level[0].hex()

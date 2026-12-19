"""Common order type and the broker interface every venue implements."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, Optional, Protocol


@dataclass
class Order:
    symbol: str
    side: str                    # "buy" | "sell"
    qty: float
    asset_class: str = "crypto"  # crypto | equity | ...
    venue: str = "paper"
    order_type: str = "market"   # market | limit
    limit_price: Optional[float] = None
    client_id: Optional[str] = None

    def __post_init__(self) -> None:
        if self.side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        if self.qty <= 0:
            raise ValueError("qty must be positive")

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Fill:
    order: Order
    price: float
    fee: float = 0.0
    venue_order_id: str = ""
    raw: dict = field(default_factory=dict)
    qty: Optional[float] = None   # filled quantity if it differs from the order (AMM slippage)


class Broker(Protocol):
    venue: str

    def get_price(self, symbol: str) -> float: ...
    def place_order(self, order: Order) -> Fill: ...
    def get_positions(self) -> Dict[str, float]: ...


class PaperBroker:
    """Fills every order instantly at the quoted price plus a fee. Default venue."""
    venue = "paper"

    def __init__(self, prices: Dict[str, float] | Callable[[str], float], fee_rate: float = 0.001):
        self._prices = prices
        self.fee_rate = fee_rate
        self.positions: Dict[str, float] = {}
        self._n = 0

    def get_price(self, symbol: str) -> float:
        return float(self._prices(symbol) if callable(self._prices) else self._prices[symbol])

    def place_order(self, order: Order) -> Fill:
        px = self.get_price(order.symbol)
        if order.order_type == "limit" and order.limit_price is not None:
            if (order.side == "buy" and px > order.limit_price) or (order.side == "sell" and px < order.limit_price):
                raise RuntimeError("limit not reached (paper broker does not rest orders)")
        signed = order.qty if order.side == "buy" else -order.qty
        self.positions[order.symbol] = self.positions.get(order.symbol, 0.0) + signed
        self._n += 1
        return Fill(order, px, abs(order.qty) * px * self.fee_rate, f"paper-{self._n}")

    def get_positions(self) -> Dict[str, float]:
        return dict(self.positions)


def env(name: str, required: bool = True) -> str:
    """Read a secret from the environment (.env is loaded by the CLI). Never hard-code keys."""
    v = os.environ.get(name, "")
    if required and not v:
        raise RuntimeError(f"{name} is not set; add it to fund-toolkit/.env (see .env.example)")
    return v

"""Investment registry, carried over from the research's `Investment` /
`InvestmentRegistry` / `TradeAndInvestmentRegistry` classes, with the
unfinished trade methods filled in."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import List, Optional


@dataclass
class Investment:
    investment_id: str
    investor: str
    instrument: str
    quantity: float
    price: float
    investment_date: str
    category: str = "private"   # private | government | political-entity | public

    def __str__(self) -> str:
        return (f"Investment ID: {self.investment_id}, Investor: {self.investor}, Instrument: "
                f"{self.instrument}, Quantity: {self.quantity}, Price: {self.price}, "
                f"Investment Date: {self.investment_date}")


@dataclass
class Trade:
    trade_id: str
    symbol: str
    side: str
    quantity: float
    price: float
    venue: str
    ts: str


class TradeAndInvestmentRegistry:
    def __init__(self) -> None:
        self.trades: List[Trade] = []
        self.investments: List[Investment] = []

    def add_investment(self, investment: Investment) -> None:
        self.investments.append(investment)

    def remove_investment_by_id(self, investment_id: str) -> None:
        self.investments = [i for i in self.investments if i.investment_id != investment_id]

    def get_investment_by_id(self, investment_id: str) -> Optional[Investment]:
        return next((i for i in self.investments if i.investment_id == investment_id), None)

    def get_investments_by_investor(self, investor: str) -> List[Investment]:
        return [i for i in self.investments if i.investor == investor]

    def get_all_investments(self) -> List[Investment]:
        return list(self.investments)

    def add_trade(self, trade: Trade) -> None:
        self.trades.append(trade)

    def trades_for(self, symbol: str) -> List[Trade]:
        return [t for t in self.trades if t.symbol == symbol]

    def to_dict(self) -> dict:
        return {"trades": [asdict(t) for t in self.trades],
                "investments": [asdict(i) for i in self.investments]}

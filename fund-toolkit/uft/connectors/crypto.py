"""Crypto exchanges through ccxt (the library the research uses throughout).

`pip install ccxt`. Keys come from the environment:
  UFT_<EXCHANGE>_KEY, UFT_<EXCHANGE>_SECRET   e.g. UFT_KRAKEN_KEY
Sandbox/testnet mode is on unless sandbox=False is passed explicitly.
"""
from __future__ import annotations

from typing import Dict

from .base import Fill, Order, env


class CcxtBroker:
    def __init__(self, exchange_id: str = "kraken", sandbox: bool = True, quote: str = "USD"):
        try:
            import ccxt  # type: ignore
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("pip install ccxt to trade crypto") from e
        self.venue = exchange_id
        self.quote = quote
        up = exchange_id.upper()
        cls = getattr(ccxt, exchange_id)
        self.ex = cls({"apiKey": env(f"UFT_{up}_KEY", required=False),
                       "secret": env(f"UFT_{up}_SECRET", required=False),
                       "enableRateLimit": True})
        if sandbox:
            try:
                self.ex.set_sandbox_mode(True)
            except Exception:  # some exchanges have no testnet
                raise RuntimeError(f"{exchange_id} has no sandbox; use PaperBroker or pass sandbox=False deliberately")

    def pair(self, symbol: str) -> str:
        return symbol if "/" in symbol else f"{symbol}/{self.quote}"

    def get_price(self, symbol: str) -> float:
        return float(self.ex.fetch_ticker(self.pair(symbol))["last"])

    def get_ohlcv(self, symbol: str, timeframe: str = "1d", limit: int = 120):
        return self.ex.fetch_ohlcv(self.pair(symbol), timeframe=timeframe, limit=limit)

    def place_order(self, order: Order) -> Fill:
        res = self.ex.create_order(self.pair(order.symbol), order.order_type, order.side, order.qty,
                                   order.limit_price, {"clientOrderId": order.client_id} if order.client_id else {})
        price = float(res.get("average") or res.get("price") or self.get_price(order.symbol))
        fee = float((res.get("fee") or {}).get("cost") or 0.0)
        return Fill(order, price, fee, str(res.get("id", "")), res)

    def get_positions(self) -> Dict[str, float]:
        bal = self.ex.fetch_balance()
        return {k: float(v) for k, v in bal.get("total", {}).items() if v}

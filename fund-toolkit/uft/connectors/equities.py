"""US stocks and ETFs through Alpaca's REST API (paper account by default).

Env: ALPACA_KEY_ID, ALPACA_SECRET_KEY. Set ALPACA_LIVE=1 only for a funded live account.
Margin (leverage up to 2x overnight under Reg T) is set on the Alpaca account;
the toolkit's Policy.max_leverage caps it further.
"""
from __future__ import annotations

import os
from typing import Dict

import requests

from .base import Fill, Order, env

PAPER = "https://paper-api.alpaca.markets"
LIVE = "https://api.alpaca.markets"
DATA = "https://data.alpaca.markets"


class AlpacaBroker:
    venue = "alpaca"

    def __init__(self, session: requests.Session | None = None):
        self.base = LIVE if os.environ.get("ALPACA_LIVE") == "1" else PAPER
        self.s = session or requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": env("ALPACA_KEY_ID"),
                               "APCA-API-SECRET-KEY": env("ALPACA_SECRET_KEY")})

    def _req(self, method: str, url: str, **kw) -> dict:
        r = self.s.request(method, url, timeout=20, **kw)
        r.raise_for_status()
        return r.json()

    def account(self) -> dict:
        return self._req("GET", f"{self.base}/v2/account")

    def get_price(self, symbol: str) -> float:
        return float(self._req("GET", f"{DATA}/v2/stocks/{symbol}/trades/latest")["trade"]["p"])

    def place_order(self, order: Order) -> Fill:
        body = {"symbol": order.symbol, "qty": str(order.qty), "side": order.side,
                "type": order.order_type, "time_in_force": "day"}
        if order.limit_price is not None:
            body["limit_price"] = str(order.limit_price)
        if order.client_id:
            body["client_order_id"] = order.client_id
        res = self._req("POST", f"{self.base}/v2/orders", json=body)
        price = float(res.get("filled_avg_price") or order.limit_price or self.get_price(order.symbol))
        return Fill(order, price, 0.0, res.get("id", ""), res)

    def get_positions(self) -> Dict[str, float]:
        return {p["symbol"]: float(p["qty"]) for p in self._req("GET", f"{self.base}/v2/positions")}

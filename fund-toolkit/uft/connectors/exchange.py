"""Client for the peer-to-peer exchange: order book, bonds, P2P credit.

`Exchange` wraps PeerExchange.sol: list markets, read the book, place and cancel
limit orders for any member wallet, and decode the trades a transaction made.
`Bonds` and `Credit` wrap BondToken.sol and CreditMarket.sol. All amounts in and
out are plain floats (whole tokens, quote-token prices); conversion to on-chain
integers uses each token's own decimals, so the same code works with 6-decimal
stablecoins on a public network.

`ExchangeBroker` lets the fund trade on the exchange through the normal engine:
each order goes in as an immediate-or-cancel limit order at the reference price
plus or minus `max_slippage`, so it can never pay more than that, and whatever
does not fill is cancelled rather than left on the book.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

from .base import Fill, Order
from .defi import Chain

ERC20_MIN_ABI = [
    {"name": "decimals", "type": "function", "stateMutability": "view", "inputs": [], "outputs": [{"type": "uint8"}]},
    {"name": "symbol", "type": "function", "stateMutability": "view", "inputs": [], "outputs": [{"type": "string"}]},
    {"name": "balanceOf", "type": "function", "stateMutability": "view", "inputs": [{"type": "address"}], "outputs": [{"type": "uint256"}]},
    {"name": "allowance", "type": "function", "stateMutability": "view", "inputs": [{"type": "address"}, {"type": "address"}], "outputs": [{"type": "uint256"}]},
    {"name": "approve", "type": "function", "stateMutability": "nonpayable", "inputs": [{"type": "address"}, {"type": "uint256"}], "outputs": [{"type": "bool"}]},
]
MAX_UINT = 2 ** 256 - 1


class Exchange:
    def __init__(self, chain: Chain, dex):
        self.c, self.dex = chain, dex
        self._tokens: Dict[str, object] = {}
        self.markets: Dict[str, dict] = {}
        self.trades: List[dict] = []      # every trade this client has sent, in order
        self.refresh()

    # ------------------------------------------------------------ markets
    def token(self, address: str):
        if address not in self._tokens:
            self._tokens[address] = self.c.w3.eth.contract(address=address, abi=ERC20_MIN_ABI)
        return self._tokens[address]

    def refresh(self) -> None:
        n = self.dex.functions.marketCount().call()
        for i in range(len(self.markets), n):
            base, quote, base_unit, min_qty, tick, min_tier, active, symbol = self.dex.functions.markets(i).call()
            qd = self.token(quote).functions.decimals().call()
            self.markets[symbol] = {"id": i, "symbol": symbol, "base": base, "quote": quote, "base_unit": base_unit,
                                    "quote_unit": 10 ** qd, "min_qty": min_qty / base_unit, "tick": tick,
                                    "min_tier": min_tier, "active": active}

    def is_active(self, symbol: str) -> bool:
        return self.dex.functions.markets(self.markets[symbol]["id"]).call()[6]

    def _px(self, m: dict, price: float, side: str) -> int:
        """Float price -> on-chain integer on the tick grid (buys round down, sells up)."""
        raw = price * m["quote_unit"] / m["tick"]
        ticks = math.floor(raw + 1e-9) if side == "buy" else math.ceil(raw - 1e-9)
        return max(ticks, 1) * m["tick"]

    def _qty(self, m: dict, qty: float) -> int:
        return int(round(qty * m["base_unit"]))

    def approve(self, who: str, symbol: Optional[str] = None) -> None:
        """Let the exchange move this member's tokens for trades (non-custodial: nothing moves until a fill)."""
        mkts = [self.markets[symbol]] if symbol else list(self.markets.values())
        for addr in {a for m in mkts for a in (m["base"], m["quote"])}:
            t = self.token(addr)
            if t.functions.allowance(who, self.dex.address).call() < MAX_UINT // 2:
                self.c.tx(t.functions.approve(self.dex.address, MAX_UINT), who, "approve exchange")

    # ------------------------------------------------------------ trading
    def place(self, who: str, symbol: str, side: str, qty: float, price: float, ioc: bool = False,
              max_matches: int = 0, memo: str = "") -> dict:
        m = self.markets[symbol]
        p, q = self._px(m, price, side), self._qty(m, qty)
        r = self.c.tx(self.dex.functions.placeOrder(m["id"], side == "buy", p, q, ioc, max_matches), who,
                      f"{'IOC ' if ioc else ''}{side} {symbol}", memo)
        res = self._decode(r, m)
        for t in res["trades"]:
            t["day"] = getattr(self.c, "day", None)
        self.trades.extend(res["trades"])
        return res

    def cancel(self, who: str, order_id: int) -> None:
        self.c.tx(self.dex.functions.cancelOrder(order_id), who, "cancel order")

    def cancel_all(self, who: str, symbol: str) -> None:
        self.c.tx(self.dex.functions.cancelAll(self.markets[symbol]["id"]), who, f"cancel quotes {symbol}")

    def _decode(self, receipt, m: dict) -> dict:
        ev = self.dex.events
        placed = ev.OrderPlaced().process_receipt(receipt, errors=_DISCARD)
        rested = ev.OrderRested().process_receipt(receipt, errors=_DISCARD)
        trades = [self._trade(t["args"], m, receipt) for t in ev.Trade().process_receipt(receipt, errors=_DISCARD)]
        dropped = [{"order": x["args"]["id"], "reason": int(x["args"]["reason"])}
                   for x in ev.OrderCanceled().process_receipt(receipt, errors=_DISCARD)]
        return {"order_id": placed[0]["args"]["id"] if placed else None,
                "filled": sum(t["qty"] for t in trades), "quote": sum(t["quote"] for t in trades),
                "fee": sum(t["fee"] for t in trades), "trades": trades,
                "rested": rested[0]["args"]["qty"] / m["base_unit"] if rested else 0.0,
                "dropped": dropped, "tx": receipt.transactionHash.to_0x_hex(), "block": receipt.blockNumber}

    def _trade(self, a, m: dict, receipt) -> dict:
        return {"symbol": m["symbol"], "maker": a["maker"], "taker": a["taker"], "taker_side": "buy" if a["takerIsBuy"] else "sell",
                "price": a["price"] / m["quote_unit"], "qty": a["qty"] / m["base_unit"],
                "quote": a["quoteAmount"] / m["quote_unit"], "fee": a["fee"] / m["quote_unit"],
                "maker_order": a["makerOrder"], "taker_order": a["takerOrder"],
                "tx": receipt.transactionHash.to_0x_hex(), "block": receipt.blockNumber}

    # ------------------------------------------------------------ reading
    def book(self, symbol: str, n: int = 10) -> dict:
        m = self.markets[symbol]
        out = {}
        for side, buy in (("bids", True), ("asks", False)):
            ids, prices, qtys, owners = self.dex.functions.depth(m["id"], buy, n).call()
            out[side] = [{"id": i, "price": p / m["quote_unit"], "qty": q / m["base_unit"], "owner": o}
                         for i, p, q, o in zip(ids, prices, qtys, owners)]
        return out

    def best(self, symbol: str) -> tuple:
        m = self.markets[symbol]
        b = self.dex.functions.bestBid(m["id"]).call()[0] / m["quote_unit"]
        a = self.dex.functions.bestAsk(m["id"]).call()[0] / m["quote_unit"]
        return (b or None, a or None)

    def last_price(self, symbol: str) -> Optional[float]:
        m = self.markets[symbol]
        p = self.dex.functions.lastPrice(m["id"]).call()
        return p / m["quote_unit"] if p else None


class _Discard:
    pass


try:  # web3 >= 6
    from web3.logs import DISCARD as _DISCARD
except Exception:  # pragma: no cover
    _DISCARD = _Discard()


class Bonds:
    """Coupon, default and redemption helpers for BondToken contracts."""

    def __init__(self, chain: Chain, bonds: Dict[str, object], settle):
        self.c, self.bonds, self.settle = chain, bonds, settle
        self.unit = 10 ** settle.functions.decimals().call()

    def pay_coupon(self, issuer: str, sym: str) -> float:
        b = self.bonds[sym]
        amt = b.functions.couponDue().call()
        self.c.tx(b.functions.payCoupon(), issuer, f"pay coupon {sym}")
        return amt / self.unit

    def claim(self, who: str, sym: str) -> float:
        b = self.bonds[sym]
        amt = b.functions.claimable(who).call()
        if amt:
            self.c.tx(b.functions.claim(), who, f"claim {sym} coupon")
        return amt / self.unit

    def claimable(self, who: str, sym: str) -> float:
        return self.bonds[sym].functions.claimable(who).call() / self.unit

    def status(self, sym: str) -> str:
        return ["performing", "defaulted", "matured"][self.bonds[sym].functions.status().call()]

    def redeem(self, who: str, sym: str) -> float:
        b = self.bonds[sym]
        before = self.settle.functions.balanceOf(who).call()
        self.c.tx(b.functions.redeem(), who, f"redeem {sym}")
        return (self.settle.functions.balanceOf(who).call() - before) / self.unit


class Credit:
    STATUS = ["requested", "active", "repaid", "liquidated", "cancelled", "defaulted"]

    def __init__(self, chain: Chain, market, asset):
        self.c, self.m, self.asset = chain, market, asset
        self.unit = 10 ** asset.functions.decimals().call()

    def loan(self, i: int) -> dict:
        (borrower, lender, coll, sym, amount, principal, rate, term, start, sale, status) = self.m.functions.loans(i).call()
        return {"id": i, "borrower": borrower, "lender": lender, "collateral": coll,
                "coll_sym": sym.rstrip(b"\0").decode(), "coll_amount": amount / 1e18, "principal": principal / self.unit,
                "rate": rate / 1e4, "term_days": term / 86400, "start": start, "sale_price": sale / self.unit,
                "status": self.STATUS[status], "due": self.m.functions.amountDue(i).call() / self.unit,
                "ltv": min(self.m.functions.ltvBps(i).call(), 10 ** 9) / 1e4 if status == 1 else None}

    def count(self) -> int:
        return self.m.functions.loanCount().call()


class ExchangeBroker:
    """Fund orders on the exchange as immediate-or-cancel limit orders."""
    venue = "dex"

    def __init__(self, exchange: Exchange, wallet: str, price_of, max_slippage: float = 0.01):
        self.x, self.wallet, self.price_of, self.max_slippage = exchange, wallet, price_of, max_slippage
        exchange.approve(wallet)

    def handles(self, symbol: str) -> bool:
        return symbol in self.x.markets

    def get_price(self, symbol: str) -> float:
        return self.price_of(symbol)

    def get_positions(self) -> Dict[str, float]:
        out = {}
        for s, m in self.x.markets.items():
            out[s] = self.x.token(m["base"]).functions.balanceOf(self.wallet).call() / m["base_unit"]
        return out

    def place_order(self, o: Order) -> Fill:
        ref = self.price_of(o.symbol)
        lim = ref * (1 + self.max_slippage) if o.side == "buy" else ref * (1 - self.max_slippage)
        m = self.x.markets[o.symbol]
        quote = self.x.token(m["quote"])
        before = quote.functions.balanceOf(self.wallet).call()
        res = self.x.place(self.wallet, o.symbol, o.side, o.qty, lim, ioc=True)
        if res["filled"] <= 0:
            raise RuntimeError(f"no {o.side} liquidity on the exchange within {self.max_slippage:.0%} of {ref:,.4f}")
        cash = (before - quote.functions.balanceOf(self.wallet).call()) / m["quote_unit"]  # >0 buy
        return Fill(o, abs(cash) / res["filled"], 0.0, res["tx"],
                    {"venue": "dex", "trades": res["trades"], "unfilled": o.qty - res["filled"]}, res["filled"])


# ---------------------------------------------------------------- deployment
def deploy_exchange(chain: Chain, admin: str, settle, oracle, fee_to: str, taker_fee_bps: int = 10,
                    max_ltv_bps: int = 6500, liq_ltv_bps: int = 8500, grace_days: int = 3) -> dict:
    """Deploy the AccessRegistry, PeerExchange and CreditMarket (credit in `settle`, collateral priced by `oracle`)."""
    registry = chain.deploy("AccessRegistry", sender=admin, label="AccessRegistry")
    dex = chain.deploy("PeerExchange", registry.address, fee_to, taker_fee_bps, sender=admin, label="PeerExchange")
    credit = chain.deploy("CreditMarket", settle.address, oracle.address, registry.address, 1, max_ltv_bps, liq_ltv_bps,
                          grace_days * 86_400, sender=admin, label="CreditMarket")
    return {"registry": registry, "dex": dex, "credit": credit}


def deploy_bond(chain: Chain, terms, settle, issuer: str, trustee: str, registry, min_tier: int = 1,
                grace_days: int = 7):
    """Deploy a BondToken from instruments.BondTerms. Face value is in the settlement token's units."""
    unit = 10 ** settle.functions.decimals().call()
    t = (terms.name, terms.symbol, terms.issuer, terms.rating, settle.address, issuer, trustee, registry.address, min_tier,
         int(round(terms.face * unit)), int(round(terms.coupon * 10_000)), terms.freq, terms.next_coupon, terms.maturity,
         grace_days * 86_400)
    return chain.deploy("BondToken", t, sender=issuer, label=f"Bond {terms.symbol}")


def list_market(chain: Chain, dex, admin: str, base, quote, symbol: str, tick: float, min_qty: float = 0.0,
                min_tier: int = 1) -> int:
    bd = base.functions.decimals().call()
    qd = quote.functions.decimals().call()
    r = chain.tx(dex.functions.listMarket(base.address, quote.address, int(round(min_qty * 10 ** bd)),
                                          int(round(tick * 10 ** qd)), min_tier, symbol), admin, f"list market {symbol}")
    return dex.events.MarketListed().process_receipt(r, errors=_DISCARD)[0]["args"]["market"]

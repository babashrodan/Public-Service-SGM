"""Read a deployed exchange from the chain into dashboard/data/testnet.json, for
dashboard/testnet.html. Read-only: needs an RPC, no key.

    python deploy/snapshot.py                    # once
    python deploy/snapshot.py --every 60         # refresh every minute

Reads markets, order books, every Trade event since deployment, KYC approvals,
bonds, member loans and the oracle's prices and GAIOS rate.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from uft.cli import _load_dotenv  # noqa: E402
from uft.connectors.defi import Chain, sym32  # noqa: E402
from uft.connectors.exchange import Credit, Exchange  # noqa: E402
from uft.live import network_name  # noqa: E402

EXPLORERS = {84532: "https://sepolia.basescan.org", 11155111: "https://sepolia.etherscan.io",
             421614: "https://sepolia.arbiscan.io", 11155420: "https://sepolia-optimism.etherscan.io",
             80002: "https://amoy.polygonscan.com"}


def logs(event, start: int, end: int, chunk: int = 2000) -> list:
    """Event logs in block chunks; halves the chunk when an RPC refuses a wide range."""
    out, a = [], start
    while a <= end:
        b = min(a + chunk - 1, end)
        try:
            out += event.get_logs(from_block=a, to_block=b)
            a = b + 1
        except Exception:
            if chunk <= 50:
                raise
            chunk //= 2
    return out


def snapshot(c: Chain, meta: dict, n_trades: int = 500) -> dict:
    abi = lambda n: c._artifact(n)["abi"]
    con = meta["contracts"]
    dex = c.w3.eth.contract(address=con["PeerExchange"], abi=abi("PeerExchange"))
    reg = c.w3.eth.contract(address=con["AccessRegistry"], abi=abi("AccessRegistry"))
    credit = c.w3.eth.contract(address=con["CreditMarket"], abi=abi("CreditMarket"))
    oracle = c.w3.eth.contract(address=con["GaiosOracle"], abi=abi("GaiosOracle"))
    settle = c.w3.eth.contract(address=con["Settlement"], abi=abi("TestToken"))
    x = Exchange(c, dex)
    head = c.block
    start = meta.get("start_block", 0)
    by_id = {m["id"]: m for m in x.markets.values()}

    markets, books = [], {}
    for s, m in x.markets.items():
        bid, ask = x.best(s)
        row = {"symbol": s, "id": m["id"], "address": m["base"], "active": x.is_active(s), "best_bid": bid, "best_ask": ask,
               "last": x.last_price(s), "volume": dex.functions.volumeQuote(m["id"]).call() / m["quote_unit"],
               "min_tier": m["min_tier"], "kind": "fx"}
        b = c.w3.eth.contract(address=m["base"], abi=abi("BondToken"))
        try:
            row.update(kind="bond", name=b.functions.name().call(), issuer=b.functions.issuerName().call(),
                       coupon=b.functions.couponBps().call() / 1e4, maturity=b.functions.maturity().call(),
                       rating=b.functions.rating().call(), status=["performing", "defaulted", "matured"][b.functions.status().call()],
                       coupons_paid=b.functions.couponsPaid().call(), outstanding=b.functions.totalSupply().call() / 1e18,
                       next_coupon=b.functions.nextCouponDate().call())
        except Exception:
            try:
                row["name"] = x.token(m["base"]).functions.symbol().call()
            except Exception:
                pass
        markets.append(row)
        if row["active"]:
            books[s] = x.book(s, 10)

    trades_raw = logs(dex.events.Trade, start, head)
    blocks = {}

    def ts(bn):
        if bn not in blocks:
            blocks[bn] = c.w3.eth.get_block(bn).timestamp
        return blocks[bn]
    trades = []
    for e in trades_raw[-n_trades:]:
        a, m = e["args"], by_id[e["args"]["market"]]
        trades.append({"block": e["blockNumber"], "time": ts(e["blockNumber"]), "tx": e["transactionHash"].to_0x_hex(),
                       "symbol": m["symbol"], "maker": a["maker"], "taker": a["taker"],
                       "side": "buy" if a["takerIsBuy"] else "sell", "price": a["price"] / m["quote_unit"],
                       "qty": a["qty"] / m["base_unit"], "quote": a["quoteAmount"] / m["quote_unit"], "fee": a["fee"] / m["quote_unit"]})

    members = {}
    for e in logs(reg.events.Allowed, start, head):
        members[e["args"]["who"]] = {"address": e["args"]["who"], "tier": e["args"]["tier"], "block": e["blockNumber"], "allowed": True}
    for e in logs(reg.events.Removed, start, head):
        if e["args"]["who"] in members:
            members[e["args"]["who"]]["allowed"] = False
    for t in trades_raw:
        for k in ("maker", "taker"):
            w = t["args"][k]
            if w in members:
                members[w]["trades"] = members[w].get("trades", 0) + 1

    cr = Credit(c, credit, settle)
    loans = [cr.loan(i) for i in range(cr.count())]
    fx_syms = [m["symbol"] for m in markets if m["kind"] == "fx"]
    prices = {s: oracle.functions.price(sym32(s)).call() / 1e18 for s in fx_syms}
    return {
        "meta": {"network": network_name(c.chain_id), "chain_id": c.chain_id, "block": head, "time": int(time.time()),
                 "start_block": start, "explorer": EXPLORERS.get(c.chain_id), "deployer": meta.get("deployer")},
        "contracts": {**con, **{f"{k} token": v for k, v in meta.get("fx", {}).items()},
                      **{f"Bond {k}": v for k, v in meta.get("bonds", {}).items()}},
        "markets": markets, "books": books, "trades": trades, "trades_total": len(trades_raw),
        "volume_total": sum(m["volume"] for m in markets), "fees_total": sum(t["args"]["fee"] for t in trades_raw) / 10 ** settle.functions.decimals().call(),
        "members": sorted(members.values(), key=lambda m: m["block"]), "loans": loans,
        "oracle": {"base_rate": oracle.functions.baseRateBps().call() / 1e4, "markets": oracle.functions.marketsCount().call(),
                   "inputs_root": "0x" + oracle.functions.inputsRoot().call().hex(), "updated": oracle.functions.updatedAt().call(),
                   "prices": prices},
        "taker_fee_bps": dex.functions.takerFeeBps().call(),
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", default=None)
    ap.add_argument("--deployment", default=None)
    ap.add_argument("--out", default=os.path.join(HERE, "..", "..", "dashboard", "data", "testnet.json"))
    ap.add_argument("--every", type=int, default=0, help="seconds between refreshes (0 = once)")
    a = ap.parse_args(argv)
    _load_dotenv(os.path.join(HERE, "..", ".env"))
    c = Chain(a.rpc or os.environ["EXCHANGE_RPC_URL"])
    meta = json.load(open(a.deployment or os.path.join(HERE, "..", "deployments", f"{c.chain_id}.json")))
    while True:
        snap = snapshot(c, meta)
        os.makedirs(os.path.dirname(a.out), exist_ok=True)
        tmp = a.out + ".tmp"
        with open(tmp, "w") as f:
            json.dump(snap, f, separators=(",", ":"), default=str)
        os.replace(tmp, a.out)
        print(f"block {snap['meta']['block']}: {snap['trades_total']} trades, {len(snap['members'])} members -> {a.out}")
        if not a.every:
            return
        time.sleep(a.every)


if __name__ == "__main__":
    main()

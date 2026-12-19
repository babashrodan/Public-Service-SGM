"""On-chain DeFi venues on an EVM chain (local anvil testnet in the demo).

`Chain` wraps web3: deploys the compiled contracts, sends transactions and
keeps a log of every one (hash, block, gas, what it did). `RouterBroker` is the
fund's single broker: it routes each order by symbol.

  WBTC, WETH          -> swap against OSD on the AMM pools          (venue "amm")
  LP-WETH             -> provide/withdraw WETH-OSD pool liquidity   (venue "defi")
  LEND-OSD            -> supply/withdraw OSD in the lending pool    (venue "defi")
  SPY, QQQ, ...       -> brokerage; cash settles on-chain in OSD    (venue "broker")

  bonds, FX tokens    -> the peer-to-peer order book, when an
                         ExchangeBroker is attached                 (venue "dex")

Fund cash is the fund wallet's OSD balance, so the ledger can be reconciled
to the chain after every run. The demo uses anvil's unlocked accounts; on a
public network pass `private_keys` to `Chain` and every transaction is signed
locally with them (keys come from .env and never leave the machine).
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from .base import Fill, Order

BUILD = os.path.join(os.path.dirname(__file__), "..", "..", "contracts", "build")
WAD = 10 ** 18


def wei(x: float) -> int:
    return int(Decimal(repr(float(x))) * WAD)


def unwei(x: int) -> float:
    return x / WAD


def sym32(s: str) -> bytes:
    return s.encode().ljust(32, b"\0")


def start_anvil(binary: str = "anvil", port: int = 8545, timeout: float = 15.0, accounts: int = 30,
                chain_id: int = 31337) -> subprocess.Popen:
    proc = subprocess.Popen([binary, "--port", str(port), "--silent", "--accounts", str(accounts), "--chain-id", str(chain_id),
                             "--balance", "100000", "--timestamp", "1782086400"],  # 2026-06-22 UTC
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    from web3 import Web3
    w3 = Web3(Web3.HTTPProvider(f"http://127.0.0.1:{port}"))
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if w3.is_connected():
                return proc
        except Exception:
            pass
        time.sleep(0.2)
    proc.kill()
    raise RuntimeError("anvil did not start")


class Chain:
    def __init__(self, rpc: str = "http://127.0.0.1:8545", private_keys: Optional[List[str]] = None):
        from web3 import Web3
        self.w3 = Web3(Web3.HTTPProvider(rpc))
        if not self.w3.is_connected():
            raise RuntimeError(f"no chain at {rpc}")
        if private_keys:
            from eth_account import Account
            from web3.middleware import SignAndSendRawMiddlewareBuilder
            accts = [Account.from_key(k) for k in private_keys]
            self.w3.middleware_onion.inject(SignAndSendRawMiddlewareBuilder.build(accts), layer=0)
            self.accounts: List[str] = [a.address for a in accts]
        else:
            self.accounts = self.w3.eth.accounts
        self.chain_id = self.w3.eth.chain_id
        self.poll = 0.002 if "127.0.0.1" in rpc or "localhost" in rpc else 0.5   # receipt polling: instant-mining local node vs public RPC
        self.names: Dict[str, str] = {}     # address -> label
        self.txlog: List[dict] = []
        self.day = 0

    def label(self, addr: str, name: str) -> None:
        self.names[addr.lower()] = name

    def name(self, addr: str) -> str:
        return self.names.get(addr.lower(), addr[:10])

    def _artifact(self, name: str) -> dict:
        with open(os.path.join(BUILD, f"{name}.json")) as f:
            return json.load(f)

    def deploy(self, name: str, *args, sender: str, label: Optional[str] = None):
        a = self._artifact(name)
        c = self.w3.eth.contract(abi=a["abi"], bytecode=a["bytecode"])
        h = c.constructor(*args).transact({"from": sender})
        r = self.w3.eth.wait_for_transaction_receipt(h, poll_latency=self.poll)
        inst = self.w3.eth.contract(address=r.contractAddress, abi=a["abi"])
        self.label(r.contractAddress, label or name)
        self._log(r, sender, label or name, "deploy", "")
        return inst

    def tx(self, fn, sender: str, what: str = "", memo: str = "", value: int = 0):
        h = fn.transact({"from": sender, "value": value})
        r = self.w3.eth.wait_for_transaction_receipt(h, poll_latency=self.poll)
        if r.status != 1:
            raise RuntimeError(f"transaction failed: {what}")
        self._log(r, sender, self.name(fn.address), what or fn.fn_name, memo)
        return r

    def _log(self, r, sender: str, target: str, what: str, memo: str) -> None:
        self.txlog.append({"day": self.day, "hash": r.transactionHash.to_0x_hex(),
                           "block": r.blockNumber, "from": self.name(sender), "to": target,
                           "what": what, "gas": r.gasUsed, "memo": memo})

    def advance(self, seconds: int) -> None:
        self.w3.provider.make_request("evm_increaseTime", [seconds])
        self.w3.provider.make_request("evm_mine", [])

    @property
    def block(self) -> int:
        return self.w3.eth.block_number

    @property
    def timestamp(self) -> int:
        return self.w3.eth.get_block("latest").timestamp


class DeFiMarket:
    """Handles to the deployed tokens, pools, lending pool and oracle."""

    def __init__(self, chain: Chain, osd, tokens: Dict[str, object], pools: Dict[str, object],
                 lending, oracle):
        self.chain, self.osd, self.tokens, self.pools, self.lending, self.oracle = chain, osd, tokens, pools, lending, oracle

    def pool_price(self, sym: str) -> float:
        p = self.pools[sym]
        return p.functions.reserve1().call() / p.functions.reserve0().call()

    def lp_price(self, sym: str, ext_price: float) -> float:
        p = self.pools[sym]
        r0, r1, s = (p.functions.reserve0().call(), p.functions.reserve1().call(), p.functions.totalShares().call())
        return (unwei(r0) * ext_price + unwei(r1)) / unwei(s)

    def lend_price(self) -> float:
        return unwei(self.lending.functions.sharePrice().call())

    def balance(self, token, who: str) -> float:
        return unwei(token.functions.balanceOf(who).call())


class RouterBroker:
    venue = "router"

    def __init__(self, chain: Chain, market: DeFiMarket, fund_wallet: str, brokerage_wallet: str,
                 price_of: Callable[[str], float], max_slippage: float = 0.02, exchange=None):
        self.c, self.m, self.fund, self.brk = chain, market, fund_wallet, brokerage_wallet
        self.exchange = exchange          # an ExchangeBroker for symbols listed on the order book
        self.price_of = price_of
        self.max_slippage = max_slippage
        for t in [market.osd, *market.tokens.values()]:
            for spender in [*market.pools.values(), market.lending]:
                chain.tx(t.functions.approve(spender.address, 2 ** 255), fund_wallet, "approve")
        market.osd.functions.approve(fund_wallet, 2 ** 255).transact({"from": brokerage_wallet})

    def venue_for(self, sym: str) -> str:
        if self.exchange is not None and self.exchange.handles(sym):
            return "dex"
        if sym in ("WBTC", "WETH"):
            return "amm"
        if sym.startswith("LP-") or sym.startswith("LEND-"):
            return "defi"
        return "broker"

    def get_price(self, symbol: str) -> float:
        return self.price_of(symbol)

    def get_positions(self) -> Dict[str, float]:
        out = {"OSD": self.m.balance(self.m.osd, self.fund)}
        for s, t in self.m.tokens.items():
            out[s] = self.m.balance(t, self.fund)
        for s, p in self.m.pools.items():
            out[f"LP-{s}"] = unwei(p.functions.sharesOf(self.fund).call())
        out["LEND-OSD"] = unwei(self.m.lending.functions.sharesOf(self.fund).call())
        if self.exchange is not None:
            out.update(self.exchange.get_positions())
        return out

    def _osd(self) -> int:
        return self.m.osd.functions.balanceOf(self.fund).call()

    def _swap(self, sym: str, token_in, amount_in: int, ref_price: float, buying: bool) -> int:
        pool = self.m.pools[sym]
        expected = amount_in / ref_price if buying else amount_in * ref_price
        min_out = int(expected * (1 - self.max_slippage))
        token_out = self.m.tokens[sym] if buying else self.m.osd
        before = token_out.functions.balanceOf(self.fund).call()
        self.c.tx(pool.functions.swapExactIn(token_in.address, amount_in, min_out), self.fund,
                  f"swap {'OSD->' + sym if buying else sym + '->OSD'}")
        return token_out.functions.balanceOf(self.fund).call() - before

    def place_order(self, o: Order) -> Fill:
        v = self.venue_for(o.symbol)
        if v == "dex":
            return self.exchange.place_order(o)
        px = self.price_of(o.symbol)
        osd0 = self._osd()
        if v == "amm":
            if o.side == "buy":
                got = self._swap(o.symbol, self.m.osd, wei(o.qty * px), px, True)
                qty = unwei(got)
            else:
                amt = min(wei(o.qty), self.m.tokens[o.symbol].functions.balanceOf(self.fund).call())
                self._swap(o.symbol, self.m.tokens[o.symbol], amt, px, False)
                qty = unwei(amt)
        elif o.symbol.startswith("LP-"):
            sym = o.symbol[3:]
            pool, token = self.m.pools[sym], self.m.tokens[sym]
            ext = self.price_of(sym)
            if o.side == "buy":
                half = wei(o.qty * px / 2)
                got = self._swap(sym, self.m.osd, half, ext, True)
                r0, r1 = pool.functions.reserve0().call(), pool.functions.reserve1().call()
                osd_needed = got * r1 // r0 + 2
                s0 = pool.functions.sharesOf(self.fund).call()
                self.c.tx(pool.functions.addLiquidity(got - 2, osd_needed), self.fund, f"add liquidity {sym}-OSD")
                qty = unwei(pool.functions.sharesOf(self.fund).call() - s0)
            else:
                shares = min(wei(o.qty), pool.functions.sharesOf(self.fund).call())
                t0 = token.functions.balanceOf(self.fund).call()
                self.c.tx(pool.functions.removeLiquidity(shares), self.fund, f"remove liquidity {sym}-OSD")
                got = token.functions.balanceOf(self.fund).call() - t0
                self._swap(sym, token, got, ext, False)
                qty = unwei(shares)
        elif o.symbol.startswith("LEND-"):
            lp = self.m.lending
            if o.side == "buy":
                s0 = lp.functions.sharesOf(self.fund).call()
                self.c.tx(lp.functions.supply(wei(o.qty * px)), self.fund, "supply OSD to lending pool")
                qty = unwei(lp.functions.sharesOf(self.fund).call() - s0)
            else:
                shares = min(wei(o.qty), lp.functions.sharesOf(self.fund).call())
                self.c.tx(lp.functions.withdraw(shares), self.fund, "withdraw OSD from lending pool")
                qty = unwei(shares)
        else:  # brokerage: stock fill at market, cash settles on-chain
            amt = wei(o.qty * px)
            if o.side == "buy":
                self.c.tx(self.m.osd.functions.transfer(self.brk, amt), self.fund, f"settle buy {o.symbol}", "to brokerage")
            else:
                self.c.tx(self.m.osd.functions.transferFrom(self.brk, self.fund, amt), self.fund, f"settle sell {o.symbol}", "from brokerage")
            qty = o.qty
        spent = unwei(osd0 - self._osd())            # >0 buy, <0 sell
        price = abs(spent) / qty if qty > 0 else px
        tx = self.c.txlog[-1]["hash"]
        return Fill(o, price, 0.0, tx, {"venue": v, "osd_delta": -spent}, qty)

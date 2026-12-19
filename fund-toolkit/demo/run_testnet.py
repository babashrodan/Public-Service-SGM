"""Run the whole system on a local EVM testnet through a simulated 180-day market.

    python demo/run_testnet.py      # starts anvil, runs, writes dashboard/data/run.json
    python -m http.server -d ../dashboard 8000   # then open http://localhost:8000

What happens:
  * anvil starts with 12 funded accounts (manager, investors, brokerage, market
    participants, treasury approvers).
  * Contracts deploy: OSD, WBTC, WETH tokens; WBTC-OSD and WETH-OSD AMM pools;
    the GAIOS oracle; a lending pool priced off the GAIOS rate; FundVault (fund
    units) and FundTreasury (2-of-3 approvals).
  * Each simulated day: prices move, arbitrageurs keep the pools in line with the
    market, other traders generate swap fees, a borrower pays interest, the GAIOS
    rate is computed from 24 sovereign yields and posted weekly.
  * The fund: investors subscribe (units issued on-chain), weekly the toolkit reads
    each asset's regime (stress -> logistic map), applies Orion tilts, rotates the
    portfolio toward target along the great circle, checks guardrails and executes
    through the router (AMM swaps, liquidity, lending, brokerage settled on-chain).
    Monthly fees go to the treasury, statements go to the HubSpot dry-run outbox,
    NAV is attested on-chain weekly and the ledger is reconciled to the chain.
  * The peer-to-peer exchange (demo/exchange_sim.py): KYC-gated order book for
    four bonds and three FX tokens, a bond dealer and an FX market maker, four
    retail members trading with each other, coupons, a default with recovery, a
    bill maturing, and secured loans between members on the credit market. The
    fund buys bonds and FX on the same book and collects its coupons.

Approvals that a person would give (large orders, treasury payouts) are scripted
here and marked as such in the output.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from demo.exchange_sim import BILL_MATURITY, MRD_RECOVERY, ExchangeSim  # noqa: E402
from demo.scenario import DAYS, generate  # noqa: E402
from uft import chaos, gaios, orion, risk  # noqa: E402
from uft.connectors.defi import Chain, DeFiMarket, RouterBroker, start_anvil, sym32, unwei, wei  # noqa: E402
from uft.connectors.exchange import ExchangeBroker  # noqa: E402
from uft.connectors.hubspot import DryRunSession, HubSpotCRM  # noqa: E402
from uft.engine import execute, plan  # noqa: E402
from uft.fund import Fund  # noqa: E402
from uft.guardrails import Policy  # noqa: E402

FUND_NAME = "Harbor Digital Fund"
TARGETS = {"WBTC": 0.12, "WETH": 0.08, "SPY": 0.15, "QQQ": 0.07, "LP-WETH": 0.06, "LEND-OSD": 0.08,
           "SVA-BILL": 0.06, "SVA-2031": 0.12, "ATL-2029": 0.08, "MRD-2027": 0.03, "EURx": 0.05, "JPYx": 0.03, "CASH": 0.07}
CLASSES = {"WBTC": "crypto", "WETH": "crypto", "SPY": "equity", "QQQ": "equity", "LP-WETH": "defi", "LEND-OSD": "defi",
           "SVA-BILL": "bond", "SVA-2031": "bond", "ATL-2029": "bond", "MRD-2027": "bond", "EURx": "fx", "JPYx": "fx"}
REGIME_SOURCE = {"WBTC": "BTC", "WETH": "ETH", "SPY": "SPY", "QQQ": "QQQ", "LP-WETH": "ETH"}
ORION_SCORES = {  # illustrative 0-100 scores, Systemic first
    "WBTC": dict(systemic=78, cashflow=60, financial=70, earnings_per_share=50, credit=62, dividend=40, banking=66, inflation=80, currency=72),
    "WETH": dict(systemic=74, cashflow=68, financial=66, earnings_per_share=58, credit=60, dividend=55, banking=62, inflation=70, currency=68),
    "SPY": dict(systemic=90, cashflow=84, financial=82, earnings_per_share=80, credit=78, dividend=76, banking=80, inflation=62, currency=85),
    "QQQ": dict(systemic=86, cashflow=86, financial=80, earnings_per_share=84, credit=74, dividend=50, banking=78, inflation=60, currency=85),
    "LP-WETH": dict(systemic=66, cashflow=72, financial=62, earnings_per_share=60, credit=58, dividend=70, banking=60, inflation=66, currency=64),
    "SVA-BILL": dict(systemic=90, cashflow=82, financial=84, earnings_per_share=70, credit=88, dividend=50, banking=86, inflation=64, currency=80),
    "SVA-2031": dict(systemic=88, cashflow=80, financial=82, earnings_per_share=70, credit=84, dividend=72, banking=85, inflation=64, currency=80),
    "ATL-2029": dict(systemic=80, cashflow=76, financial=74, earnings_per_share=72, credit=70, dividend=74, banking=76, inflation=64, currency=82),
    "MRD-2027": dict(systemic=50, cashflow=35, financial=38, earnings_per_share=40, credit=25, dividend=70, banking=45, inflation=55, currency=70),
    "EURx": dict(systemic=86, cashflow=70, financial=78, earnings_per_share=60, credit=75, dividend=40, banking=80, inflation=72, currency=78),
    "JPYx": dict(systemic=84, cashflow=66, financial=76, earnings_per_share=58, credit=72, dividend=30, banking=80, inflation=78, currency=74),
}
INVESTORS = [  # day, id, name, email, OSD amount (all sample people)
    (0, "lp1", "Ada Lee", "ada.lee@example.com", 1_000_000),
    (45, "lp2", "Ben Okafor", "ben.okafor@example.com", 600_000),
    (120, "lp3", "Cora Diaz", "cora.diaz@example.com", 400_000),
]
REDEMPTIONS = [(150, "lp1", 0.20)]
# Manager overrides tried on purpose, to show the guardrails refusing them.
OVERRIDES = [
    (98, "buy", "WBTC", 0.30, "Manager tries to buy the crypto dip with 30% of NAV in one order"),
    (140, "leverage", None, 1.5, "Manager asks to borrow up to 1.5x NAV to buy more QQQ"),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", default="http://127.0.0.1:8545")
    ap.add_argument("--anvil", default=shutil.which("anvil") or os.environ.get("ANVIL", "anvil"))
    ap.add_argument("--no-start", action="store_true", help="use an already running node")
    ap.add_argument("--out", default=os.path.join(HERE, "..", "..", "dashboard", "data", "run.json"))
    a = ap.parse_args()

    proc = None if a.no_start else start_anvil(a.anvil)
    try:
        run(a.rpc, a.out)
    finally:
        if proc:
            proc.terminate()


def run(rpc: str, out_path: str) -> None:
    sc = generate()
    c = Chain(rpc)
    A = c.accounts
    R = dict(admin=A[0], fund=A[1], lp1=A[2], lp2=A[3], lp3=A[4], brokerage=A[5], arb=A[6], trader=A[7],
             lender=A[8], borrower=A[9], compliance=A[10], cfo=A[11])
    labels = dict(admin="Market admin / GP", fund="Fund wallet (manager)", lp1="Investor Ada Lee", lp2="Investor Ben Okafor",
                  lp3="Investor Cora Diaz", brokerage="Brokerage settlement", arb="Arbitrage desk", trader="Market traders",
                  lender="Other lenders", borrower="Borrower", compliance="Compliance officer (KYC, approver)", cfo="Approver: CFO")
    for k, v in R.items():
        c.label(v, labels[k])
    tx = c.tx

    # ------------------------------------------------------------- deploy
    osd = c.deploy("TestToken", "Orion System Drachma", "OSD", sender=R["admin"], label="OSD token")
    toks = {"WBTC": c.deploy("TestToken", "Wrapped BTC", "WBTC", sender=R["admin"], label="WBTC token"),
            "WETH": c.deploy("TestToken", "Wrapped ETH", "WETH", sender=R["admin"], label="WETH token")}
    oracle = c.deploy("GaiosOracle", sender=R["admin"], label="GaiosOracle")
    pools = {s: c.deploy("AMMPool", t.address, osd.address, sender=R["admin"], label=f"AMM {s}-OSD") for s, t in toks.items()}
    lending = c.deploy("LendingPool", osd.address, toks["WETH"].address, oracle.address, sym32("WETH"),
                       sender=R["admin"], label="LendingPool OSD")
    vault = c.deploy("FundVault", f"{FUND_NAME} units", "HDF", sender=R["fund"], label="FundVault")
    treasury = c.deploy("FundTreasury", [R["fund"], R["compliance"], R["cfo"]], 2, sender=R["admin"], label="FundTreasury")
    market = DeFiMarket(c, osd, toks, pools, lending, oracle)

    def mint(token, who, amount, memo=""):
        tx(token.functions.mint(who, wei(amount)), R["admin"], f"mint {amount:,.0f}", memo)

    def approve_all(who):
        for t in [osd, *toks.values()]:
            for sp in [*pools.values(), lending]:
                t.functions.approve(sp.address, 2 ** 255).transact({"from": who})

    ext0 = {"WBTC": sc.px("BTC", 0), "WETH": sc.px("ETH", 0)}
    seed = {"WBTC": 400, "WETH": 10_000}
    for s, q in seed.items():
        mint(toks[s], R["admin"], q, "pool seed")
        mint(osd, R["admin"], q * ext0[s], "pool seed")
    approve_all(R["admin"])
    for s, q in seed.items():
        tx(pools[s].functions.addLiquidity(wei(q), wei(q * ext0[s])), R["admin"], f"seed {s}-OSD pool")
    for who, amounts in [("arb", (200_000_000, 2_000, 50_000)), ("trader", (20_000_000, 200, 5_000)),
                         ("lender", (3_000_000, 0, 0)), ("borrower", (300_000, 0, 1_500)), ("brokerage", (20_000_000, 0, 0))]:
        o, b, e = amounts
        mint(osd, R[who], o, labels[who])
        if b:
            mint(toks["WBTC"], R[who], b, labels[who])
        if e:
            mint(toks["WETH"], R[who], e, labels[who])
        approve_all(R[who])
    tx(oracle.functions.postPrices([sym32("WBTC"), sym32("WETH")], [wei(ext0["WBTC"]), wei(ext0["WETH"])]), R["admin"], "post prices")
    gaios_hist: list = []
    idx = gaios.base_rate(sc.yields[0], sc.prime[0], gaios_hist)
    tx(oracle.functions.postIndex(idx.base_rate_bps, idx.markets, bytes.fromhex(idx.inputs_root[2:])), R["admin"], "post GAIOS index")
    tx(lending.functions.supply(wei(3_000_000)), R["lender"], "supply OSD")
    tx(lending.functions.depositCollateral(wei(1_500)), R["borrower"], "deposit WETH collateral")
    tx(lending.functions.borrow(wei(1_800_000)), R["borrower"], "borrow OSD")

    daily, trades, approvals, attestations, recon, events, treasury_log = [], [], [], [], [], [], []
    flows = gaios.FlowLedger()
    sim = ExchangeSim(c, A, R, osd, toks, oracle, sc, np.random.default_rng(23), events, flows)
    sim.deploy(R["admin"], R["compliance"])
    labels.update({k: c.name(R[k]) for k in R if k not in labels})

    # --------------------------------------------------------------- fund
    fund = Fund(FUND_NAME, "OSD", 0.02, 0.20)
    fund.targets = dict(TARGETS)
    fund.symbol_classes = dict(CLASSES)
    policy = Policy(live_trading=True, max_position_pct=0.25,
                    max_asset_class_pct={"crypto": 0.40, "equity": 0.45, "defi": 0.35, "bond": 0.40, "fx": 0.12},
                    max_leverage=1.0, max_order_notional=400_000, min_cash_pct=0.02,
                    approval_above_notional=150_000, allowed_venues=["amm", "defi", "broker", "dex"])
    eqty = {"SPY", "QQQ"}

    def price_of(sym: str) -> float:
        if sym in sim.symbols:
            return sim.fair(sym, c.day)
        if sym in ("WBTC", "WETH"):
            return sc.px("BTC" if sym == "WBTC" else "ETH", c.day)
        if sym in eqty:
            return sc.px(sym, c.day)
        if sym == "LP-WETH":
            return market.lp_price("WETH", sc.px("ETH", c.day))
        if sym == "LEND-OSD":
            return market.lend_price()
        raise KeyError(sym)

    sim.admit(R["fund"], labels["fund"])
    router = RouterBroker(c, market, R["fund"], R["brokerage"], price_of,
                          exchange=ExchangeBroker(sim.x, R["fund"], price_of, max_slippage=0.01))
    crm_session = DryRunSession()
    crm = HubSpotCRM(session=crm_session, token="dry-run")
    rng = np.random.default_rng(11)
    bench_units = None

    def arbitrage(sym: str, P: float) -> None:
        p = pools[sym]
        r0, r1 = p.functions.reserve0().call(), p.functions.reserve1().call()
        k = r0 * r1
        t0 = math.sqrt(k / P)
        if t0 < r0 * 0.999:          # pool too cheap: buy the token with OSD
            amt = int((math.sqrt(k * P) - r1) / 0.997)
            tx(p.functions.swapExactIn(osd.address, amt, 0), R["arb"], f"arbitrage buy {sym}")
        elif t0 > r0 * 1.001:        # pool too dear: sell the token
            amt = int((t0 - r0) / 0.997)
            tx(p.functions.swapExactIn(toks[sym].address, amt, 0), R["arb"], f"arbitrage sell {sym}")

    def noise(sym: str) -> None:
        p = pools[sym]
        r0 = p.functions.reserve0().call()
        amt = int(r0 * rng.uniform(0.002, 0.008))
        before = osd.functions.balanceOf(R["trader"]).call()
        tx(p.functions.swapExactIn(toks[sym].address, amt, 0), R["trader"], f"trade {sym}")
        got = osd.functions.balanceOf(R["trader"]).call() - before
        tx(p.functions.swapExactIn(osd.address, got, 0), R["trader"], f"trade {sym}")

    def reconcile(day: int) -> dict:
        pos = router.get_positions()
        rows = {"CASH (OSD)": (fund.cash, pos["OSD"])}
        for s in ("WBTC", "WETH", "LP-WETH", "LEND-OSD"):
            rows[s] = (fund.positions[s].qty if s in fund.positions else 0.0, pos[s])
        rows["Fund units (vault)"] = (fund.total_units, unwei(vault.functions.totalSupply().call()))
        for s in sim.symbols:
            if s in pos and (pos[s] > 0 or s in fund.positions):
                rows[s] = (fund.positions[s].qty if s in fund.positions else 0.0, pos[s])
        brk = {s: fund.positions[s].qty for s in eqty if s in fund.positions}
        worst = max(abs(l - ch) / max(abs(l), 1.0) for l, ch in rows.values())
        return {"day": day, "rows": {k: [round(l, 6), round(ch, 6)] for k, (l, ch) in rows.items()},
                "brokerage_positions": brk, "max_rel_diff": worst, "ok": worst < 1e-6}

    def treasury_payout(day: int) -> None:
        bal = osd.functions.balanceOf(treasury.address).call()
        if bal == 0:
            return
        data = osd.encode_abi("transfer", args=[R["admin"], bal])
        r = tx(treasury.functions.propose(osd.address, 0, data, f"Fee payout to GP {unwei(bal):,.0f} OSD", 30 * 86400),
               R["fund"], "propose fee payout")
        pid = treasury.functions.proposalCount().call() - 1
        r2 = tx(treasury.functions.approve(pid), R["compliance"], "approve payout")
        r3 = tx(treasury.functions.execute(pid), R["cfo"], "execute payout")
        treasury_log.append({"day": day, "proposal": pid, "amount": unwei(bal), "approvals": ["Fund manager", "Compliance"],
                             "executed_by": "CFO", "txs": [x.transactionHash.to_0x_hex() for x in (r, r2, r3)], "scripted": True})

    # ---------------------------------------------------------------- days
    for day in range(DAYS):
        c.day = day
        if day > 0:
            c.advance(86_400)
        ext = {"WBTC": sc.px("BTC", day), "WETH": sc.px("ETH", day)}
        tx(oracle.functions.postPrices([sym32("WBTC"), sym32("WETH")], [wei(ext["WBTC"]), wei(ext["WETH"])]),
           R["admin"], "post prices")
        for s in pools:
            arbitrage(s, ext[s])
            noise(s)
        idx = gaios.base_rate(sc.yields[day], sc.prime[day], gaios_hist)
        gaios_hist.append(idx.blended)
        if day % 7 == 0:
            tx(oracle.functions.postIndex(idx.base_rate_bps, idx.markets, bytes.fromhex(idx.inputs_root[2:])),
               R["admin"], "post GAIOS index", f"{idx.base_rate:.2%} from {idx.markets} markets")
        sim.step(day, idx.base_rate)
        if day == MRD_RECOVERY:
            fund.targets.pop("MRD-2027", None)        # market closed; nothing left to buy
        if day % 30 == 15:  # borrower pays the interest accrued so far
            owed = unwei(lending.functions.debtOf(R["borrower"]).call()) - 1_800_000
            if owed > 0:
                mint(osd, R["borrower"], owed, "borrower income")
                tx(lending.functions.repay(wei(owed)), R["borrower"], "repay interest")

        sim.collect(fund, R["fund"], day)
        if day == BILL_MATURITY:
            fund.targets.pop("SVA-BILL", None)        # matured and redeemed
        prices = {s: price_of(s) for s in CLASSES if s in fund.targets or s in fund.positions}
        fund.mark(prices)
        fund.hurdle_rate = idx.base_rate

        for d, iid, name, email, amount in INVESTORS:
            if d != day:
                continue
            mint(osd, R[iid], amount, "bank deposit on-ramp (Plaid, simulated)")
            r = tx(osd.functions.transfer(R["fund"], wei(amount)), R[iid], "subscribe", name)
            fund.add_investor(iid, name, email)
            units = fund.subscribe(iid, amount)
            tx(vault.functions.setMember(R[iid], True), R["fund"], "allowlist investor", name)
            tx(vault.functions.issue(R[iid], wei(units), sym32(f"sub-{iid}-{day}")), R["fund"], "issue units", name)
            flows.book(day, "Mi", amount, f"Subscription: {name}", r.transactionHash.to_0x_hex())
            events.append({"day": day, "kind": "subscription", "text": f"{name} subscribed {amount:,.0f} OSD for {units:,.2f} units at {amount / units:,.2f}"})

        for d, iid, frac in REDEMPTIONS:
            if d != day:
                continue
            inv = fund.investors[iid]
            units = inv.units * frac
            paid = fund.redeem(iid, units)
            r = tx(osd.functions.transfer(R[iid], wei(paid)), R["fund"], "pay redemption", inv.name)
            tx(vault.functions.redeem(R[iid], wei(units), sym32(f"red-{iid}-{day}")), R["fund"], "burn units", inv.name)
            flows.book(day, "Mo", paid, f"Redemption: {inv.name}", r.transactionHash.to_0x_hex())
            events.append({"day": day, "kind": "redemption", "text": f"{inv.name} redeemed {units:,.2f} units for {paid:,.0f} OSD"})

        for d, kind, sym, size, text in OVERRIDES:
            if d != day:
                continue
            from uft.connectors.base import Order
            from uft.guardrails import check
            if kind == "buy":
                o = Order(sym, "buy", size * fund.nav / prices[sym], CLASSES[sym], router.venue_for(sym))
                dec = check(o, fund, policy, prices[sym])
            else:  # leverage: buy QQQ worth (size - 1) x NAV beyond available cash
                need = (size - 1) * fund.nav + fund.cash
                o = Order("QQQ", "buy", need / prices["QQQ"], "equity", "broker")
                dec = check(o, fund, policy, prices["QQQ"])
            trades.append({"day": day, "symbol": o.symbol, "side": "buy", "status": "blocked", "venue": o.venue,
                           "notional": round(o.qty * prices[o.symbol], 2), "reasons": dec.reasons, "override": text})
            events.append({"day": day, "kind": "guardrail", "text": f"Refused: {text.lower()}"})

        regimes = {s: chaos.market_regime(sc.history(src, day)) for s, src in REGIME_SOURCE.items()}
        if fund.investors and (day == 0 or day % 7 == 0 or day in [d for d, *_ in INVESTORS]):
            first = not fund.positions
            step = 1.6 if first else 0.15
            orion_res = {k: orion.score(v) for k, v in ORION_SCORES.items()}
            hold = {"SVA-BILL"} if 105 <= day < BILL_MATURITY else set()   # held to maturity once its book winds down
            pl = plan(fund, prices, policy, venue=router.venue_for, regimes=regimes, orion=orion_res, max_step_rad=step, hold=hold)
            for po in pl.orders:
                if po.decision.allowed and po.decision.needs_approval:
                    approvals.append({"day": day, "symbol": po.order.symbol, "side": po.order.side,
                                      "notional": round(po.order.qty * po.price, 2), "by": "Fund manager (scripted)"})
            results = execute(fund, pl, router, approved=True)
            for po, res in zip(pl.orders, results):
                row = {"day": day, "symbol": po.order.symbol, "side": po.order.side, "status": res["status"],
                       "venue": router.venue_for(po.order.symbol)}
                if res["status"] == "filled":
                    row.update(qty=abs(res["qty"]), price=res["price"], notional=round(abs(res["qty"]) * res["price"], 2),
                               ref_price=po.price, tx=res["venue_order_id"])
                    if row["venue"] == "broker":
                        flows.book(day, "M_inter", row["notional"], f"Brokerage settlement {po.order.side} {po.order.symbol}", row["tx"])
                else:
                    reasons = res.get("reasons", [])
                    row.update(notional=round(po.order.qty * po.price, 2),
                               reasons=["venue refused: price moved past the 2% slippage limit" if "slippage" in r else r for r in reasons])
                trades.append(row)
            events.append({"day": day, "kind": "rebalance",
                           "text": f"Rebalance: drift {pl.drift_rad * 57.2958:.1f}°, {sum(r['status'] == 'filled' for r in results)} orders filled"
                                   + "".join(f", {sum(r['status'] == k for r in results)} {k}" for k in ("blocked", "failed") if any(r['status'] == k for r in results))})

        if day % 30 == 29:
            m = fund.accrue_management_fee(30)
            r = tx(osd.functions.transfer(treasury.address, wei(m)), R["fund"], "management fee to treasury")
            flows.book(day, "M_outer", m, "Management fee (2%/yr)", r.transactionHash.to_0x_hex())
            crm.sync_fund(fund, with_statement=True)
            events.append({"day": day, "kind": "statement", "text": f"Monthly statements: {len(fund.investors)} investor{'s' if len(fund.investors) != 1 else ''} synced to HubSpot outbox"})
        if day in (89, 179):
            pf = fund.crystallize_performance_fee(90 / 365)
            if pf > 0:
                r = tx(osd.functions.transfer(treasury.address, wei(pf)), R["fund"], "performance fee to treasury")
                flows.book(day, "M_outer", pf, "Performance fee (20% over HWM and GAIOS hurdle)", r.transactionHash.to_0x_hex())
            events.append({"day": day, "kind": "fees", "text": f"Quarter end: performance fee {pf:,.0f} OSD (hurdle {idx.base_rate:.2%})"})
            treasury_payout(day)

        if day % 7 == 6 or day == DAYS - 1:
            att = fund.attestation()
            r = tx(vault.functions.attestNav(int(round(att["nav_per_unit"] * 1e6)), bytes.fromhex(att["merkle_root"][2:])),
                   R["fund"], "attest NAV")
            attestations.append({"day": day, "nav": att["nav"], "nav_per_unit": att["nav_per_unit"], "root": att["merkle_root"],
                                 "tx": r.transactionHash.to_0x_hex(), "block": r.blockNumber,
                                 "leaves": att["leaves"] if day == DAYS - 1 else None})
            recon.append(reconcile(day))

        if bench_units is None and fund.total_units:
            bench_units = {"SPY": 0.6 * 100 / sc.px("SPY", day), "BTC": 0.4 * 100 / sc.px("BTC", day)}
        lp = lending
        util = lp.functions.utilization().call() / 1e18
        daily.append({
            "d": day, "date": sc.dates[day], "phase": sc.phase_name(day),
            "nav": round(fund.nav, 2), "npu": round(fund.nav_per_unit, 4),
            "bench": round(sum(u * sc.px(s, day) for s, u in bench_units.items()), 4) if bench_units else 100.0,
            "cash": round(fund.cash, 2), "units": round(fund.total_units, 4),
            "w": {k: round(v, 4) for k, v in fund.weights().items()},
            "wc": {k: round(v, 4) for k, v in fund.weights("asset_class").items()},
            "px": {s: sc.px(s, day) for s in ("BTC", "ETH", "SPY", "QQQ")},
            "amm": {s: round(market.pool_price(s), 2) for s in pools},
            "r": {s: round(chaos.market_regime(sc.history(s, day)).r, 4) for s in ("BTC", "ETH", "SPY", "QQQ")},
            "gaios": round(idx.base_rate, 6), "prime": sc.prime[day],
            "borrow": lp.functions.borrowRateBps().call() / 10_000, "util": round(util, 4),
            "lendPx": round(market.lend_price(), 8), "lpPx": round(prices["LP-WETH"], 6),
            "x": sim.snapshot(day),
        })
        if day % 30 == 0:
            print(f"day {day:3d}  NAV {fund.nav:>14,.2f}  NAV/unit {fund.nav_per_unit:8.3f}  block {c.block}")

    # ------------------------------------------------------------- output
    npu = np.array([r["npu"] for r in daily])
    bench = np.array([r["bench"] for r in daily])
    rets, brets = risk.returns(npu), risk.returns(bench)
    rf = float(np.mean([r["gaios"] for r in daily]))
    metrics = {
        "fund": {"return": float(npu[-1] / npu[0] - 1), "sharpe": risk.sharpe(rets, rf), "max_drawdown": risk.max_drawdown(npu),
                 "var95": risk.value_at_risk(rets), "vol": float(rets.std(ddof=1) * math.sqrt(365))},
        "bench": {"return": float(bench[-1] / bench[0] - 1), "sharpe": risk.sharpe(brets, rf), "max_drawdown": risk.max_drawdown(bench),
                  "var95": risk.value_at_risk(brets), "vol": float(brets.std(ddof=1) * math.sqrt(365))},
        "btc_return": sc.px("BTC", DAYS - 1) / sc.px("BTC", 0) - 1,
    }
    final_regimes = {s: chaos.market_regime(sc.history(src, DAYS - 1)).as_dict() for s, src in REGIME_SOURCE.items()}
    contracts = {c.name(x.address): x.address for x in [osd, *toks.values(), *pools.values(), oracle, lending, vault, treasury]}
    ex_out = sim.output(R["fund"], labels, DAYS - 1)
    contracts.update(ex_out["contracts"])
    gas = sum(t["gas"] for t in c.txlog)
    fund_txs = [t for t in c.txlog if t["from"] == labels["fund"] or t["to"] in ("FundVault", "FundTreasury")]
    out = {
        "meta": {"fund": FUND_NAME, "chain": "anvil local testnet", "chain_id": c.w3.eth.chain_id, "blocks": c.block,
                 "tx_count": len(c.txlog), "gas_total": gas, "start": sc.dates[0], "end": sc.dates[-1], "days": DAYS,
                 "simulated": True, "seed": 2026},
        "targets": TARGETS, "classes": CLASSES, "orion": {k: orion.score(v).as_dict() for k, v in ORION_SCORES.items()},
        "orion_inputs": ORION_SCORES, "policy": policy.__dict__, "regimes": final_regimes, "metrics": metrics,
        "daily": daily, "trades": trades, "approvals": approvals, "attestations": attestations, "recon": recon,
        "events": events, "treasury": treasury_log, "flows": flows.as_list(), "flow_totals": flows.totals(),
        "investors": [{"id": i.investor_id, "name": i.name, "email": i.email, "units": round(i.units, 4),
                       "value": round(fund.investor_value(i.investor_id), 2), "contributed": i.contributed,
                       "withdrawn": round(i.withdrawn, 2), "crm": i.crm_contact_id,
                       "wallet": R[i.investor_id], "vault_units": unwei(vault.functions.balanceOf(R[i.investor_id]).call())}
                      for i in fund.investors.values()],
        "fund_final": {"nav": fund.nav, "npu": fund.nav_per_unit, "cash": fund.cash, "fees_paid": fund.fees_paid,
                       "hwm": fund.high_water_mark, "positions": {s: {"qty": p.qty, "price": p.last_price, "value": p.value,
                                                                     "class": p.asset_class} for s, p in fund.positions.items()}},
        "crm_outbox": {"count": len(crm_session.outbox),
                       "by_path": {p: sum(1 for o in crm_session.outbox if o["path"].startswith(p)) for p in
                                   ("/crm/v3/objects/contacts", "/crm/v3/objects/notes", "/crm/v4", "/crm/v3/objects/deals")},
                       "sample": crm_session.outbox[-3:]},
        "gaios_last": idx.as_dict(), "yields_last": sc.yields[-1],
        "contracts": contracts, "wallets": {labels[k]: v for k, v in R.items()},
        "fund_txs": fund_txs[-60:], "tx_kinds": _count(c.txlog),
        "pools": {s: {"reserve_token": unwei(p.functions.reserve0().call()), "reserve_osd": unwei(p.functions.reserve1().call()),
                      "fund_share": p.functions.sharesOf(R["fund"]).call() / max(p.functions.totalShares().call(), 1)} for s, p in pools.items()},
        "lending": {"total_assets": unwei(lending.functions.totalAssets().call()), "debt": unwei(lending.functions.totalDebt().call()),
                    "util": lending.functions.utilization().call() / 1e18, "borrow_rate": lending.functions.borrowRateBps().call() / 1e4,
                    "fund_shares": unwei(lending.functions.sharesOf(R["fund"]).call()), "share_price": market.lend_price()},
        "treasury_balance": unwei(osd.functions.balanceOf(treasury.address).call()),
        "exchange": ex_out,
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(out, f, separators=(",", ":"), default=float)
    print(f"done: {len(c.txlog)} transactions over {c.block} blocks -> {out_path}")
    print(f"fund {metrics['fund']['return']:+.2%}  benchmark {metrics['bench']['return']:+.2%}  "
          f"max drawdown {metrics['fund']['max_drawdown']:.2%} vs {metrics['bench']['max_drawdown']:.2%}  "
          f"reconciled: {all(r['ok'] for r in recon)}")


def _count(log):
    out = {}
    for t in log:
        k = t["what"].split(" ")[0]
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


if __name__ == "__main__":
    main()

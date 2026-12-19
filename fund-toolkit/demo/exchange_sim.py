"""The peer-to-peer exchange inside the testnet demo: bonds, FX and member credit.

Members (all simulated): a bond dealer and an FX market maker quote both sides
every day; three issuers sell their bonds on the book and pay coupons; four
retail members trade with the market makers, with each other and with the fund,
and lend to and borrow from one another on the credit market. A compliance
officer puts every wallet on the access list before it can trade.

Bond yields come from the GAIOS base rate plus a spread for each issuer, so the
whole fixed-income market moves with the rate the oracle posts. One issuer
(Meridian Lending) misses a coupon in the crash and defaults: that is scripted,
to show the trustee, default and recovery path working.
"""
from __future__ import annotations

import calendar
import math
from datetime import date
from typing import Dict, List

from uft import instruments as ins
from uft.connectors.defi import sym32, unwei, wei
from uft.connectors.exchange import Bonds, Credit, Exchange, deploy_bond, deploy_exchange, list_market

T0 = 1_782_086_400          # day 0, 2026-06-22 UTC
DAY = 86_400


def ts(d: date) -> int:
    return calendar.timegm(d.timetuple())


def T(day: float) -> int:
    return int(T0 + day * DAY)


BONDS = [  # terms, yield spread over GAIOS, spread beta to the credit-stress series, issue size (bonds)
    (ins.BondTerms("SVA-BILL", "Sovereign A 4-month bill", "Sovereign A Treasury", 0.0, 1, T(120), T(120),
                   rating="AA", kind="bill"), -0.0060, 0.0, 30_000),
    (ins.BondTerms("SVA-2031", "Sovereign A 5.75% 2031", "Sovereign A Treasury", 0.0575, 4, ts(date(2031, 6, 15)), T(60),
                   rating="AA", kind="sovereign"), 0.0010, 0.0, 60_000),
    (ins.BondTerms("ATL-2029", "Atlas Infrastructure 7.25% 2029", "Atlas Infrastructure plc", 0.0725, 4,
                   ts(date(2029, 9, 30)), T(30), rating="BBB", kind="corporate"), 0.0165, 3.0, 40_000),
    (ins.BondTerms("MRD-2027", "Meridian Lending 11.5% 2027", "Meridian Lending Co", 0.115, 4, ts(date(2027, 12, 31)), T(85),
                   rating="B-", kind="high_yield"), 0.0550, 25.0, 15_000),
]
ISSUER_ROLE = {"SVA-BILL": "iss_sov", "SVA-2031": "iss_sov", "ATL-2029": "iss_atl", "MRD-2027": "iss_mrd"}
FX_SYMS = ["EURx", "GBPx", "JPYx"]
FX_NAMES = {"EURx": "Test euro token", "GBPx": "Test pound token", "JPYx": "Test yen token"}
FX_TICK = {"EURx": 0.0001, "GBPx": 0.0001, "JPYx": 0.00000001}
FX_SIZE = {"EURx": 300_000, "GBPx": 250_000, "JPYx": 50_000_000}
HALF_SPREAD = {"SVA-BILL": 0.04, "SVA-2031": 0.12, "ATL-2029": 0.30, "MRD-2027": 0.60}
DEALER_SIZE = {"SVA-BILL": 2_500, "SVA-2031": 3_000, "ATL-2029": 2_500, "MRD-2027": 800}
MRD_MISSED, MRD_DEFAULT, MRD_RECOVERY, RECOVERY_PER_BOND = 85, 93, 160, 38.0
BILL_CLOSE, BILL_MATURITY = 117, 120
MEMBERS = ["maya", "omar", "lin", "sam", "noor", "ravi"]
ROLES = {
    "dealer": "Bond dealer (market maker)", "fxmm": "FX market maker", "iss_sov": "Issuer: Sovereign A Treasury",
    "iss_atl": "Issuer: Atlas Infrastructure", "iss_mrd": "Issuer: Meridian Lending", "maya": "Member: Maya",
    "omar": "Member: Omar", "lin": "Member: Lin", "sam": "Member: Sam", "noor": "Member: Noor", "ravi": "Member: Ravi",
    "trustee": "Bond trustee",
    "exfee": "Exchange operator (fees)",
}
# Loans between members: day, borrower, lender, principal, term days, spread over GAIOS, collateral, LTV at start,
# day repaid (None = not repaid: overdue or still running), resale (day listed, buyer)
LOANS = [
    (3, "omar", "lin", 50_000, 60, 0.020, "WETH", 0.45, 63, (30, "maya")),
    (10, "sam", "maya", 120_000, 120, 0.035, "WBTC", 0.60, None, None),
    (40, "lin", "omar", 80_000, 90, 0.025, "EURx", 0.60, 128, None),
    (100, "sam", "lin", 30_000, 45, 0.060, "WETH", 0.50, None, None),
    (115, "maya", "sam", 60_000, 45, 0.030, "WBTC", 0.50, 158, None),
    (150, "omar", "lin", 40_000, 60, 0.025, "EURx", 0.55, None, None),
]


def _n(q: float) -> str:
    return f"{q:,.0f}" if q >= 100 else f"{q:,.4g}"


class ExchangeSim:
    def __init__(self, c, A: List[str], R: Dict[str, str], osd, toks: Dict[str, object], oracle, sc, rng, events, flows):
        self.c, self.osd, self.toks, self.oracle, self.sc, self.rng = c, osd, toks, oracle, sc, rng
        self.events, self.flows = events, flows
        for i, k in enumerate(ROLES):
            R[k] = A[12 + i]
            c.label(R[k], ROLES[k])
        self.R = R
        self.terms = {b[0].symbol: b[0] for b in BONDS}
        self.spread = {b[0].symbol: (b[1], b[2]) for b in BONDS}
        self.issue_size = {b[0].symbol: b[3] for b in BONDS}
        self.base_rate = 0.06
        self.resting: Dict[str, List[tuple]] = {m: [] for m in MEMBERS}
        self.loan_log: List[dict] = []
        self.bond_log: List[dict] = []
        self.loan_ids: List[int] = []
        self.closed: set = set()

    # ------------------------------------------------------------------ setup
    def deploy(self, admin: str, compliance: str) -> None:
        c, R, tx = self.c, self.R, self.c.tx
        st = deploy_exchange(c, admin, self.osd, self.oracle, R["exfee"], taker_fee_bps=10)
        self.registry, self.dex, self.credit_c = st["registry"], st["dex"], st["credit"]
        tx(self.registry.functions.setCompliance(compliance), admin, "hand KYC list to compliance")
        self.fx = {s: c.deploy("TestToken", FX_NAMES[s], s, sender=admin, label=f"{s} token") for s in FX_SYMS}
        self.bonds = {}
        for s, t in self.terms.items():
            self.bonds[s] = deploy_bond(c, t, self.osd, R[ISSUER_ROLE[s]], R["trustee"], self.registry)
        for s, b in self.bonds.items():
            list_market(c, self.dex, admin, b, self.osd, s, tick=0.01, min_tier=1)
        for s, t in self.fx.items():
            list_market(c, self.dex, admin, t, self.osd, s, tick=FX_TICK[s], min_tier=1)
        self.x = Exchange(c, self.dex)
        self.B = Bonds(c, self.bonds, self.osd)
        self.C = Credit(c, self.credit_c, self.osd)
        self.compliance = compliance

        tiers = {"dealer": 3, "fxmm": 3, "iss_sov": 3, "iss_atl": 3, "iss_mrd": 3, "trustee": 3,
                 **{m: 1 for m in MEMBERS}}
        for k, t in tiers.items():
            tx(self.registry.functions.allow(R[k], t, sym32(f"kyc-file-{k}")), compliance, "KYC approve", ROLES[k])
        self.kyc_count = len(tiers)

        def mint(token, who, amt, memo=""):
            tx(token.functions.mint(R[who], wei(amt)), admin, f"mint {amt:,.0f}", memo)
        mint(self.osd, "dealer", 30_000_000, "dealer capital")
        mint(self.osd, "fxmm", 20_000_000, "FX maker capital")
        for s, amt in (("EURx", 6_000_000), ("GBPx", 5_000_000), ("JPYx", 900_000_000)):
            mint(self.fx[s], "fxmm", amt, "FX inventory (fiat-backed stand-in)")
        for k in ("iss_sov", "iss_atl", "iss_mrd"):
            mint(self.osd, k, 2_000_000, "issuer coupon account")
        mint(self.osd, "trustee", 1_000_000, "recovery pool (scripted)")
        for m in MEMBERS:
            mint(self.osd, m, 600_000, "member deposit")
            mint(self.fx["EURx"], m, 60_000, "member deposit")
            mint(self.toks["WETH"], m, 80, "member deposit")
            mint(self.toks["WBTC"], m, 4, "member deposit")
        for k in ("dealer", "fxmm", "iss_sov", "iss_atl", "iss_mrd", *MEMBERS):
            self.x.approve(R[k])
        for k in ("iss_sov", "iss_atl", "iss_mrd"):
            for s, b in self.bonds.items():
                if ISSUER_ROLE[s] == k:
                    tx(self.osd.functions.approve(b.address, 2 ** 255), R[k], "approve coupon payments")
        for s, b in self.bonds.items():
            tx(self.osd.functions.approve(b.address, 2 ** 255), R["trustee"], "approve recovery")
        for m in MEMBERS:
            for t in (self.osd, self.toks["WETH"], self.toks["WBTC"], self.fx["EURx"]):
                tx(t.functions.approve(self.credit_c.address, 2 ** 255), R[m], "approve credit market")
        self.post_prices(0)

    def admit(self, who: str, label: str, tier: int = 3) -> None:
        self.c.tx(self.registry.functions.allow(who, tier, sym32("kyc-file-fund")), self.compliance, "KYC approve", label)
        self.kyc_count += 1

    # ------------------------------------------------------------------ prices
    @property
    def symbols(self) -> List[str]:
        return list(self.bonds) + FX_SYMS

    def yield_of(self, s: str, day: int) -> float:
        sp, beta = self.spread[s]
        return self.base_rate + sp + beta * self.sc.spreads[day]

    def fair(self, s: str, day: int) -> float:
        if s in self.fx:
            return self.sc.fx[s][day]
        if s == "MRD-2027":
            if day >= MRD_RECOVERY:
                return 0.0
            if day >= MRD_DEFAULT:
                return 40.0
            if day > MRD_MISSED:
                return 52.0
        if s == "SVA-BILL" and day >= BILL_MATURITY:
            return 100.0
        return ins.price(self.terms[s], self.yield_of(s, day), T(day))

    def kind(self, s: str) -> str:
        return "fx" if s in self.fx else "bond"

    def post_prices(self, day: int) -> None:
        syms = FX_SYMS
        self.c.tx(self.oracle.functions.postPrices([sym32(s) for s in syms], [wei(self.fair(s, day)) for s in syms]),
                  self.R["admin"], "post FX prices")

    # ------------------------------------------------------------------ the day
    def step(self, day: int, base_rate: float) -> None:
        self.base_rate = base_rate
        self.post_prices(day)
        self._lifecycle(day)
        self._quote(day)
        self._members(day)
        self._credit(day)

    def _ensure(self, k: str, token, amount: float) -> None:
        """Top a member up from their bank (a deposit) if a loan step needs more than they hold."""
        have = unwei(token.functions.balanceOf(self.R[k]).call())
        if have < amount:
            self.c.tx(token.functions.mint(self.R[k], wei(amount - have + 1)), self.R["admin"], "member deposit", self.who(k))

    @staticmethod
    def who(k: str) -> str:
        return ROLES[k].split(": ")[-1]

    def _event(self, day, kind, text):
        self.events.append({"day": day, "kind": kind, "text": text})

    def _lifecycle(self, day: int) -> None:
        R, tx = self.R, self.c.tx
        if day == 0:   # primary issuance on the book; the dealer underwrites most of it
            for s, n in self.issue_size.items():
                iss = R[ISSUER_ROLE[s]]
                tx(self.bonds[s].functions.issue(iss, wei(n)), iss, f"issue {s}", f"{n:,} bonds")
                px = round(self.fair(s, 0), 2)
                self.x.place(iss, s, "sell", n, px, memo="primary issue")
                self.x.place(R["dealer"], s, "buy", int(n * 0.6), px, ioc=True, memo="underwrite")
                self.bond_log.append({"day": 0, "symbol": s, "what": "issued", "text": f"{n:,} bonds offered at {px:.2f}; dealer took 60%"})
            self._event(0, "exchange", f"Exchange opened: 4 bonds and 3 FX pairs listed, {self.kyc_count} wallets KYC-approved")
        if day == 14:
            for s in self.bonds:
                self.x.cancel_all(R[ISSUER_ROLE[s]], s)
            self._event(14, "exchange", "Primary books closed; unsold bonds withdrawn by issuers")
        for s, t in self.terms.items():
            if s in self.closed or t.coupon <= 0 or t.next_coupon > t.maturity:
                continue
            due_day = math.ceil((t.next_coupon - T0) / DAY)
            if day != due_day:
                continue
            if s == "MRD-2027":
                self.bond_log.append({"day": day, "symbol": s, "what": "missed", "text": "Coupon not paid (scripted)"})
                self._event(day, "default", f"{t.issuer} missed its {t.coupon:.2%} coupon; {7}-day grace starts")
                continue
            amt = self.B.pay_coupon(R[ISSUER_ROLE[s]], s)
            t.next_coupon += t.period
            self.bond_log.append({"day": day, "symbol": s, "what": "coupon", "amount": amt,
                                  "text": f"Coupon paid: {amt:,.0f} OSD to holders"})
            self._event(day, "coupon", f"{t.name}: coupon of {amt:,.0f} OSD paid to holders")
            for m in MEMBERS + ["dealer"]:
                self.B.claim(R[m], s)
        if day == MRD_DEFAULT:
            tx(self.bonds["MRD-2027"].functions.declareDefault(), R["trustee"], "declare default MRD-2027")
            self.bond_log.append({"day": day, "symbol": "MRD-2027", "what": "default", "text": "Trustee declared default"})
            self._event(day, "default", "Trustee declared Meridian Lending 11.5% 2027 in default; it trades on at recovery value")
        if day == MRD_RECOVERY:
            supply = unwei(self.bonds["MRD-2027"].functions.totalSupply().call())
            amt = supply * RECOVERY_PER_BOND
            tx(self.bonds["MRD-2027"].functions.depositRecovery(wei(amt)), R["trustee"], "pay recovery MRD-2027")
            for k in MEMBERS + ["dealer"]:
                self.B.claim(R[k], "MRD-2027")
                self.x.cancel_all(R[k], "MRD-2027")
            tx(self.dex.functions.setMarketActive(self.x.markets["MRD-2027"]["id"], False), R["admin"], "close market MRD-2027")
            self.closed.add("MRD-2027")
            self.bond_log.append({"day": day, "symbol": "MRD-2027", "what": "recovery", "amount": amt,
                                  "text": f"Recovery {RECOVERY_PER_BOND:.0f} per bond paid; market closed"})
            self._event(day, "default", f"Meridian recovery paid: {RECOVERY_PER_BOND:.0f} OSD per bond ({amt:,.0f} OSD); market closed")
        if day == BILL_CLOSE:
            for k in MEMBERS + ["dealer"]:
                self.x.cancel_all(R[k], "SVA-BILL")
            tx(self.dex.functions.setMarketActive(self.x.markets["SVA-BILL"]["id"], False), R["admin"], "close market SVA-BILL")
            self.closed.add("SVA-BILL")
        if day == BILL_MATURITY:
            tx(self.bonds["SVA-BILL"].functions.fundPrincipal(), R["iss_sov"], "fund principal SVA-BILL")
            for k in MEMBERS + ["dealer"]:
                if self.bonds["SVA-BILL"].functions.balanceOf(R[k]).call():
                    self.B.redeem(R[k], "SVA-BILL")
            self.bond_log.append({"day": day, "symbol": "SVA-BILL", "what": "matured", "text": "Principal funded; holders redeemed at 100"})
            self._event(day, "coupon", "Sovereign A bill matured: holders redeemed at 100")

    def _quote(self, day: int) -> None:
        R = self.R
        for s in self.symbols:
            if s in self.closed:
                continue
            fair = self.fair(s, day)
            if s in self.fx:
                mm, hs, size = R["fxmm"], fair * 0.0003, FX_SIZE[s]
            else:
                mm, size = R["dealer"], DEALER_SIZE[s]
                hs = HALF_SPREAD[s] * (5 if s == "MRD-2027" and day > MRD_MISSED else 1)
            self.x.cancel_all(mm, s)
            base = self.x.token(self.x.markets[s]["base"])
            inv = unwei(base.functions.balanceOf(mm).call())
            # post-only: never cross a member's resting order, sit one tick behind it instead
            tick = self.x.markets[s]["tick"] / self.x.markets[s]["quote_unit"]
            best_bid, best_ask = self.x.best(s)
            bid = fair - hs if best_ask is None else min(fair - hs, best_ask - tick)
            ask = fair + hs if best_bid is None else max(fair + hs, best_bid + tick)
            self.x.place(mm, s, "buy", size, bid, memo="quote")
            if inv > 1:
                self.x.place(mm, s, "sell", min(size, inv), ask, memo="quote")

    def _members(self, day: int) -> None:
        R, x, rng = self.R, self.x, self.rng
        active = [s for s in self.symbols if s not in self.closed]
        for m in MEMBERS:
            for oid, d in list(self.resting[m]):
                if day - d >= 3:
                    if self.dex.functions.orders(oid).call()[4] > 0:
                        x.cancel(R[m], oid)
                    self.resting[m].remove((oid, d))
            for _ in range(int(rng.poisson(1.3))):
                self._member_order(m, day, active)

    def _member_order(self, m: str, day: int, active: List[str]) -> None:
        R, x, rng = self.R, self.x, self.rng
        if True:
            s = active[int(rng.integers(len(active)))]
            fair = self.fair(s, day)
            base = x.token(x.markets[s]["base"])
            held = max(base.functions.balanceOf(R[m]).call() - 10 ** 12, 0) / 1e18   # a hair under, so float rounding never oversells
            side = "buy" if rng.random() < 0.55 else "sell"
            if s in self.fx:
                qty = round(float(rng.uniform(10_000, 80_000)) / fair, 0)
                hs = fair * 0.0003
            else:
                qty = round(float(rng.uniform(40, 400)), 0)
                hs = HALF_SPREAD[s]
            if side == "sell" and held < qty:
                if held < 1:
                    side = "buy"
                else:
                    qty = math.floor(held)
            # most orders sit inside the dealer's quotes, so members meet each other first
            aggr = float(rng.uniform(-0.9, 1.3)) * hs
            px = fair + aggr if side == "buy" else fair - aggr
            if px <= 0:
                return
            if side == "buy":
                cash = unwei(self.osd.functions.balanceOf(R[m]).call())
                qty = min(qty, math.floor(cash * 0.5 / (px * 1.001)))
                if qty < 1:
                    return
            res = x.place(R[m], s, side, qty, px)
            if res["rested"] > 0:
                self.resting[m].append((res["order_id"], day))

    def _credit(self, day: int) -> None:
        R, C, cm, tx = self.R, self.C, self.credit_c, self.c.tx
        for i, (d, b, l, amt, term, spread, coll, ltv, repay_day, resale) in enumerate(LOANS):
            if day == d:
                rate = self.base_rate + spread
                px = self.sc.px("BTC" if coll == "WBTC" else "ETH", day) if coll in ("WBTC", "WETH") else self.fair(coll, day)
                qty = round(amt / (ltv * px), 6)
                token = self.toks[coll] if coll in self.toks else self.fx[coll]
                self._ensure(b, token, qty)
                self._ensure(l, self.osd, amt)
                tx(cm.functions.request(token.address, sym32(coll), wei(qty), wei(amt), int(round(rate * 1e4)), term * DAY),
                   R[b], "request loan", f"{amt:,} OSD for {term}d")
                lid = C.count() - 1
                self.loan_ids.append(lid)
                tx(cm.functions.fund(lid), R[l], "fund loan", f"loan {lid}")
                self.loan_log.append({"day": day, "loan": lid, "what": "funded",
                                      "text": f"{self.who(l)} lent {amt:,} OSD to {self.who(b)} at {rate:.2%} for {term} days against {_n(qty)} {coll}"})
                self._event(day, "credit", f"P2P loan: {self.who(l)} lent {amt:,} OSD to {self.who(b)} at {rate:.2%}, {coll} collateral")
            if i < len(self.loan_ids):
                lid = self.loan_ids[i]
                if resale and day == resale[0] and C.loan(lid)["status"] == "active":
                    due = C.loan(lid)["due"]
                    price = round(due * 1.002, 2)
                    tx(cm.functions.list(lid, wei(price)), R[l], "list loan for sale", f"loan {lid}")
                    self._ensure(resale[1], self.osd, price)
                    tx(cm.functions.buy(lid), R[resale[1]], "buy loan", f"loan {lid}")
                    self.loan_log.append({"day": day, "loan": lid, "what": "sold",
                                          "text": f"{self.who(l)} sold the loan to {self.who(resale[1])} for {price:,.2f} OSD"})
                    self._event(day, "credit", f"Debt trade: loan {lid} sold by {self.who(l)} to {self.who(resale[1])} for {price:,.0f} OSD")
                if repay_day is not None and day == repay_day and C.loan(lid)["status"] == "active":
                    due = C.loan(lid)["due"]
                    have = unwei(self.osd.functions.balanceOf(R[b]).call())
                    if have < due * 1.001:
                        tx(self.osd.functions.mint(R[b], wei(due * 1.001 - have)), R["admin"], "borrower income")
                    tx(cm.functions.repay(lid), R[b], "repay loan", f"loan {lid}")
                    self.loan_log.append({"day": day, "loan": lid, "what": "repaid", "text": f"Repaid {due:,.2f} OSD; collateral returned"})
                    self._event(day, "credit", f"Loan {lid} repaid: {due:,.0f} OSD")
        for lid in self.loan_ids:
            if cm.functions.canLiquidate(lid).call():
                ln = C.loan(lid)
                overdue = self.c.timestamp > ln["start"] + ln["term_days"] * DAY + 3 * DAY
                holder = next(k for k, v in self.R.items() if v == ln["lender"] and k in MEMBERS)
                tx(cm.functions.liquidate(lid), ln["lender"], "liquidate loan", f"loan {lid}")
                what = "defaulted" if overdue else "liquidated"
                text = (f"Overdue: {self.who(holder)} took the {_n(ln['coll_amount'])} {ln['coll_sym']} collateral" if overdue else
                        f"Collateral fell to LTV {ln['ltv']:.0%}: {self.who(holder)} took the {_n(ln['coll_amount'])} {ln['coll_sym']}")
                self.loan_log.append({"day": day, "loan": lid, "what": what, "text": text})
                self._event(day, "credit", f"Loan {lid} {what}: " + text.split(": ", 1)[1])

    # ------------------------------------------------------------------ fund hooks
    def collect(self, fund, wallet: str, day: int) -> None:
        """Claim coupons/recoveries into the fund wallet and book them; redeem matured bills."""
        for s in self.bonds:
            amt = self.B.claimable(wallet, s)
            if amt > 0:
                self.B.claim(wallet, s)
                fund.receive_income(s, amt, "coupon" if self.B.status(s) != "defaulted" else "recovery")
                self.flows.book(day, "Mi", amt, f"Coupon: {s}", self.c.txlog[-1]["hash"])
                self._event(day, "coupon", f"Fund received {amt:,.0f} OSD coupon on {s}")
        if day == BILL_MATURITY and "SVA-BILL" in fund.positions:
            qty = fund.positions["SVA-BILL"].qty
            paid = self.B.redeem(wallet, "SVA-BILL")
            fund.record_fill("SVA-BILL", -qty, paid / qty, "bond", "dex")
            self.flows.book(day, "M_inter", paid, "Bill redemption at maturity", self.c.txlog[-1]["hash"])
            self._event(day, "coupon", f"Fund redeemed {qty:,.0f} Sovereign A bills for {paid:,.0f} OSD")

    # ------------------------------------------------------------------ output
    def snapshot(self, day: int) -> dict:
        out = {}
        for s in self.symbols:
            b, a = (None, None) if s in self.closed else self.x.best(s)
            row = [round(self.fair(s, day), 8), b and round(b, 8), a and round(a, 8)]
            if s in self.bonds:
                row.append(round(self.yield_of(s, day), 6) if self.fair(s, day) > 0 and not (s == "MRD-2027" and day > MRD_MISSED) else None)
            out[s] = row
        return out

    def output(self, fund_wallet: str, labels: Dict[str, str], day: int) -> dict:
        name = lambda a: self.c.name(a)
        trades = self.x.trades
        markets = []
        for s, m in self.x.markets.items():
            ts_ = [t for t in trades if t["symbol"] == s]
            row = {"symbol": s, "kind": self.kind(s), "id": m["id"], "address": m["base"], "active": s not in self.closed,
                   "trades": len(ts_), "volume": round(sum(t["quote"] for t in ts_), 2), "fees": round(sum(t["fee"] for t in ts_), 2),
                   "last": ts_[-1]["price"] if ts_ else None, "fair": round(self.fair(s, day), 8)}
            if s in self.bonds:
                t = self.terms[s]
                row.update(name=t.name, issuer=t.issuer, coupon=t.coupon, maturity=t.maturity, rating=t.rating, bond_kind=t.kind,
                           status=self.B.status(s), coupons_paid=self.bonds[s].functions.couponsPaid().call(),
                           outstanding=unwei(self.bonds[s].functions.totalSupply().call()),
                           ytm=None if s in self.closed or s == "MRD-2027" else round(self.yield_of(s, day), 6),
                           duration=None if s in self.closed or s == "MRD-2027" else round(
                               ins.modified_duration(t, self.yield_of(s, day), T(day)), 2))
            else:
                row.update(name=FX_NAMES[s], issuer="Fiat-backed stand-in (test token)")
            markets.append(row)
        books = {s: self.x.book(s, 8) for s in self.symbols if s not in self.closed}
        for bk in books.values():
            for side in bk.values():
                for o in side:
                    o["owner"] = name(o["owner"])
        mem = {}
        for t in trades:
            for role, who in (("maker", t["maker"]), ("taker", t["taker"])):
                k = name(who)
                e = mem.setdefault(k, {"member": k, "trades": 0, "volume": 0.0, "maker_volume": 0.0, "taker_volume": 0.0, "fees": 0.0})
                e["trades"] += 1
                e["volume"] += t["quote"]
                e[f"{role}_volume"] += t["quote"]
                if role == "taker":
                    e["fees"] += t["fee"]
        for k in ("dealer", "fxmm", *MEMBERS):
            e = mem.setdefault(ROLES[k], {"member": ROLES[k], "trades": 0, "volume": 0.0, "maker_volume": 0.0, "taker_volume": 0.0, "fees": 0.0})
            w = self.R[k]
            hold = sum(unwei(x.functions.balanceOf(w).call()) * self.fair(s, day)
                       for s, x in list(self.bonds.items()) + list(self.fx.items()))
            e.update(osd=round(unwei(self.osd.functions.balanceOf(w).call()), 2), holdings=round(hold, 2))
        pair_counts = {"member_to_member": 0, "with_market_maker": 0, "with_fund": 0}
        mm = {self.R["dealer"], self.R["fxmm"]}
        for t in trades:
            if fund_wallet in (t["maker"], t["taker"]):
                pair_counts["with_fund"] += 1
            elif t["maker"] in mm or t["taker"] in mm:
                pair_counts["with_market_maker"] += 1
            else:
                pair_counts["member_to_member"] += 1
        loans = []
        for lid in self.loan_ids:
            ln = self.C.loan(lid)
            loans.append({**{k: ln[k] for k in ("id", "coll_sym", "coll_amount", "principal", "rate", "term_days", "status", "due", "ltv")},
                          "borrower": name(ln["borrower"]), "lender": name(ln["lender"]),
                          "events": [e for e in self.loan_log if e["loan"] == lid]})
        slim = [{"day": t["day"], "s": t["symbol"], "maker": name(t["maker"]), "taker": name(t["taker"]), "side": t["taker_side"],
                 "px": round(t["price"], 8), "qty": round(t["qty"], 4), "q": round(t["quote"], 2), "tx": t["tx"]} for t in trades]
        vol_by_day: Dict[int, Dict[str, float]] = {}
        for t in trades:
            v = vol_by_day.setdefault(t["day"], {})
            v[t["symbol"]] = v.get(t["symbol"], 0.0) + t["quote"]
        return {
            "markets": markets, "books": books, "members": sorted(mem.values(), key=lambda e: -e["volume"]),
            "trades_total": len(trades), "volume_total": round(sum(t["quote"] for t in trades), 2),
            "fees_total": round(sum(t["fee"] for t in trades), 2), "pairs": pair_counts,
            "recent_trades": slim[-400:], "fund_trades": [t for t in slim if fund_wallet in (t["maker"], t["taker"]) or
                                                          labels["fund"] in (t["maker"], t["taker"])],
            "volume_by_day": {d: {k: round(v, 2) for k, v in vv.items()} for d, vv in vol_by_day.items()},
            "loans": loans, "loan_log": self.loan_log, "bond_log": self.bond_log,
            "contracts": {"AccessRegistry": self.registry.address, "PeerExchange": self.dex.address,
                          "CreditMarket": self.credit_c.address,
                          **{f"Bond {s}": b.address for s, b in self.bonds.items()},
                          **{f"{s} token": t.address for s, t in self.fx.items()}},
            "kyc": {"approved": self.kyc_count, "officer": "Compliance officer"},
            "taker_fee_bps": 10,
        }

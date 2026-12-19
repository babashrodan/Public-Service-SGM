import json
import math

import numpy as np
import pytest

from uft import chaos, kinematics, orion, risk
from uft.amm import SwapExchange
from uft.cli import main as cli
from uft.connectors.base import Order, PaperBroker
from uft.connectors.hubspot import HubSpotCRM
from uft.engine import execute, plan
from uft.fund import Fund, merkle_root
from uft.guardrails import Policy, check


def seeded_fund():
    f = Fund("Test Fund")
    f.add_investor("a", "Ada", "ada@example.com")
    f.add_investor("b", "Ben", "ben@example.com")
    f.subscribe("a", 60_000)
    f.subscribe("b", 40_000)
    return f


# ---------------------------------------------------------------- fund ledger
def test_units_are_fair_across_timing():
    f = seeded_fund()
    f.record_fill("BTC", 0.5, 100_000, "crypto")      # 50k into BTC
    f.mark({"BTC": 120_000})                           # +10k gain
    assert f.nav == pytest.approx(110_000)
    assert f.nav_per_unit == pytest.approx(110)
    units = f.subscribe("c" if "c" in f.investors else f.add_investor("c", "Cy").investor_id, 11_000)
    assert units == pytest.approx(100)                 # late money pays today's price
    assert f.investor_value("a") == pytest.approx(66_000)


def test_redeem_needs_cash():
    f = seeded_fund()
    f.record_fill("SPY", 180, 500, "equity")
    with pytest.raises(ValueError):
        f.redeem("a", 600)                             # 60k > 10k cash
    paid = f.redeem("b", 50)
    assert paid == pytest.approx(5_000)


def test_two_and_twenty_with_high_water_mark():
    f = seeded_fund()
    f.record_fill("BTC", 1, 50_000)
    f.mark({"BTC": 70_000})                            # NAV 120k, NPU 120
    perf = f.crystallize_performance_fee()
    assert perf == pytest.approx(0.2 * 20 * 1000)      # 20% of 20/unit on 1000 units
    hwm = f.high_water_mark
    f.mark({"BTC": 60_000})
    assert f.crystallize_performance_fee() == 0        # below HWM: no fee
    assert f.high_water_mark == hwm
    mgmt = f.accrue_management_fee(365)
    assert mgmt == pytest.approx(0.02 * (f.nav + mgmt))


def test_save_load_roundtrip(tmp_path):
    f = seeded_fund()
    f.record_fill("ETH", 2, 3000)
    p = tmp_path / "fund.json"
    f.save(p)
    g = Fund.load(p)
    assert g.nav == pytest.approx(f.nav) and g.investors["a"].units == f.investors["a"].units


def test_attestation_root_changes_with_holdings():
    f = seeded_fund()
    r1 = f.attestation()["merkle_root"]
    f.record_fill("ETH", 1, 3000)
    assert f.attestation()["merkle_root"] != r1
    assert merkle_root(["x"]) == merkle_root(["x"])


# --------------------------------------------------------------------- chaos
def test_regimes_follow_bifurcation_diagram():
    assert chaos.classify(2.8).name == "stable"
    assert chaos.classify(3.3).name == "cyclical"
    assert chaos.classify(3.52).name == "bifurcating"
    assert chaos.classify(3.9).name == "chaotic"
    assert chaos.classify(3.83).name == "bifurcating"  # period-3 window: negative Lyapunov
    assert chaos.lyapunov_exponent(3.9) > 0 > chaos.lyapunov_exponent(2.8)


def test_fit_r_reads_regime_from_series():
    calm = chaos.logistic_map(2.7, 0.2, 80)
    wild = chaos.logistic_map(3.95, 0.2, 80)
    assert chaos.regime_of(calm).name in ("stable", "cyclical")
    assert chaos.regime_of(wild).name == "chaotic"


def test_research_logistic_with_shipping_matches():
    xs = chaos.logistic_map(3.2, 0.5, 3, friction=0.1)
    assert xs[1] == pytest.approx(3.2 * 0.5 * 0.5 + 0.1)


# ---------------------------------------------------------------- kinematics
def test_research_rotation_matrix_preserves_length():
    p = np.array([1.0, 2.0, 3.0])
    q = kinematics.rotate_3d(p, math.radians(30), math.radians(45), math.radians(60))
    assert np.linalg.norm(q) == pytest.approx(np.linalg.norm(p))


def test_slerp_steps_are_valid_and_bounded():
    cur = {"BTC": 0.7, "CASH": 0.3}
    tgt = {"BTC": 0.2, "SPY": 0.5, "CASH": 0.3}
    path = kinematics.rebalance_path(cur, tgt, 0.05)
    prev = cur
    for step in path:
        assert sum(step.values()) == pytest.approx(1)
        assert min(step.values()) >= -1e-12
        assert kinematics.angle(prev, step) <= 0.05 + 1e-9
        prev = step
    assert kinematics.angle(path[-1], tgt) < 1e-6


def test_angular_velocity():
    h = [{"A": 1.0}, {"A": 0.5, "B": 0.5}]
    assert kinematics.angular_velocity(h, [0, 2]) == pytest.approx(math.pi / 4 / 2)


# --------------------------------------------------------------------- orion
GOOD = dict(currency=70, inflation=60, banking=65, dividend=50, credit=70,
            earnings_per_share=75, financial=80, cashflow=85, systemic=90)


def test_orion_lifo_weights():
    assert orion.LIFO_ORDER[0] == "systemic" and orion.LIFO_ORDER[-1] == "currency"
    assert sum(orion.WEIGHTS.values()) == pytest.approx(1)
    assert orion.WEIGHTS["systemic"] > orion.WEIGHTS["currency"]


def test_orion_systemic_gate():
    assert orion.score(GOOD).passed
    bad = orion.score({**GOOD, "systemic": 20})
    assert not bad.passed and bad.stopped_at == "systemic"


# ---------------------------------------------------------------------- risk
def test_markowitz_beats_equal_weight():
    rng = np.random.default_rng(1)
    R = np.column_stack([rng.normal(0.001, s, 500) for s in (0.01, 0.03, 0.05)])
    w = risk.markowitz(R, ["low", "mid", "high"])
    wv = np.array(list(w.values()))
    cov = np.cov(R, rowvar=False)
    eq = np.full(3, 1 / 3)
    assert wv @ cov @ wv < eq @ cov @ eq
    assert wv.sum() == pytest.approx(1) and wv.min() >= 0
    assert w["low"] > w["high"]


def test_risk_basics():
    assert risk.max_drawdown([100, 120, 90, 130]) == pytest.approx(-0.25)
    assert risk.liquidity(1_000_000, 99.5, 100.5) == pytest.approx(1_000_000 / 0.01)
    assert risk.RiskTool.calculate_variance([1, 1, 1]) == 0


# ----------------------------------------------------------------------- amm
def test_constant_product_cannot_be_drained():
    ex = SwapExchange(fee=0.0)
    ex.add_liquidity("OSD", "ETH", 1_000_000, 500)
    out = ex.swap("OSD", "ETH", 10_000_000)
    assert out < 500
    pool = ex.liquidity_pools["ETH_OSD"]
    assert pool["ETH"] * pool["OSD"] == pytest.approx(1_000_000 * 500)


# ---------------------------------------------------------------- guardrails
def test_guardrails():
    f = seeded_fund()
    pol = Policy()
    assert not check(Order("BTC", "buy", 1, venue="kraken"), f, pol, 50_000).allowed      # live off
    d = check(Order("BTC", "buy", 0.6, venue="paper"), f, pol, 50_000)                     # 30% > 25%
    assert not d.allowed and any("of NAV" in r for r in d.reasons)
    assert check(Order("BTC", "buy", 0.4, venue="paper"), f, pol, 50_000).allowed
    pol.kill_switch = True
    assert not check(Order("BTC", "buy", 0.1), f, pol, 50_000).allowed


def test_guardrails_leverage():
    f = seeded_fund()
    pol = Policy(max_position_pct=2.0, max_order_notional=1e9, max_asset_class_pct={})
    assert not check(Order("SPY", "buy", 300, "equity"), f, pol, 500).allowed   # 150k on 100k NAV
    pol.max_leverage = 2.0
    assert check(Order("SPY", "buy", 300, "equity"), f, pol, 500).allowed


def test_live_orders_need_approval():
    f = seeded_fund()
    pol = Policy(live_trading=True)
    d = check(Order("BTC", "buy", 0.1, venue="kraken"), f, pol, 50_000)
    assert d.allowed and d.needs_approval


# -------------------------------------------------------------------- engine
def test_plan_and_execute_on_paper():
    f = seeded_fund()
    f.targets = {"BTC": 0.25, "ETH": 0.20, "SPY": 0.25, "CASH": 0.30}
    f.symbol_classes = {"SPY": "equity"}
    prices = {"BTC": 100_000, "ETH": 4_000, "SPY": 600}
    pl = plan(f, prices, Policy(), max_step_rad=0.2)
    assert pl.orders and all(o.decision.allowed for o in pl.orders)
    res = execute(f, pl, PaperBroker(prices))
    assert all(r["status"] == "filled" for r in res)
    after = kinematics.angle(f.weights(), pl.target)
    assert after < pl.drift_rad
    assert f.nav == pytest.approx(100_000, rel=0.01)


def test_chaotic_regime_holds_more_cash():
    f = seeded_fund()
    f.targets = {"BTC": 0.5, "CASH": 0.5}
    regs = {"BTC": chaos.classify(3.9)}
    pl = plan(f, {"BTC": 100_000}, Policy(max_position_pct=1), regimes=regs, max_step_rad=3)
    assert pl.target["BTC"] == pytest.approx(0.5 * 0.40)


# ------------------------------------------------------------------- hubspot
class FakeResp:
    def __init__(self, data, code=200):
        self._d, self.status_code, self.content = data, code, b"x"

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self):
        self.headers, self.calls, self.n = {}, [], 0

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("json")))
        if url.endswith("/search"):
            return FakeResp({"results": []})
        self.n += 1
        return FakeResp({"id": str(self.n)})


def test_hubspot_sync_creates_contacts_and_notes():
    s = FakeSession()
    crm = HubSpotCRM(session=s, token="test")
    f = seeded_fund()
    out = crm.sync_fund(f, with_statement=True)
    assert len(out) == 2
    posts = [c for c in s.calls if c[0] == "POST" and c[1].endswith("/crm/v3/objects/contacts")]
    assert posts[0][2]["properties"]["email"] == "ada@example.com"
    notes = [c for c in s.calls if c[1].endswith("/notes")]
    assert "Proof-of-fund root" in notes[0][2]["properties"]["hs_note_body"]
    assert s.headers["Authorization"] == "Bearer test"


# ----------------------------------------------------------------------- cli
def test_cli_end_to_end(tmp_path, capsys):
    d = str(tmp_path / "fund")
    run = lambda *a: (cli(["--dir", d, *a]), json.loads(capsys.readouterr().out))[1]
    run("init", "Demo Fund")
    run("investor", "lp1", "Lee", "--email", "lee@example.com")
    assert run("subscribe", "lp1", "50000")["units_issued"] == pytest.approx(500)
    run("target", "BTC:crypto=0.2", "SPY:equity=0.25")
    out = run("rebalance", "BTC=100000", "SPY=600", "--max-step", "2")
    assert all(r["status"] == "filled" for r in out["results"])
    st = run("status")
    assert st["weights"]["SPY"] == pytest.approx(0.25, abs=0.01)
    assert run("attest")["merkle_root"].startswith("0x")

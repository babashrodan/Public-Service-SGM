"""GAIOS, stress regime, CRM dry-run, failure handling, and an on-chain
integration test that runs against anvil when it is installed."""
import os
import shutil

import numpy as np
import pytest

from uft import chaos, gaios
from uft.connectors.base import Order
from uft.connectors.hubspot import DryRunSession, HubSpotCRM
from uft.engine import execute, plan
from uft.fund import Fund
from uft.guardrails import Policy


def test_gaios_base_rate_blends_and_rolls():
    y = {"A": 0.04, "B": 0.06}
    idx = gaios.base_rate(y, prime=0.08)
    assert idx.raw_average == pytest.approx(0.05)
    assert idx.blended == pytest.approx(0.75 * 0.05 + 0.25 * 0.08)
    assert idx.base_rate_bps == round(idx.base_rate * 10_000)
    rolled = gaios.base_rate(y, 0.08, history=[0.02] * 29)
    assert rolled.base_rate < idx.base_rate                       # rolling average lags
    assert gaios.base_rate({"A": 0.041, "B": 0.06}, 0.08).inputs_root != idx.inputs_root


def test_flow_ledger():
    f = gaios.FlowLedger()
    f.book(0, "Mi", 100, "sub")
    f.book(1, "Mo", 30, "red")
    f.book(1, "M_outer", 2, "fee")
    f.book(2, "M_inter", 50, "broker")
    assert f.net_external() == 68
    with pytest.raises(ValueError):
        f.book(0, "Mx", 1, "bad")


def test_stress_regime_rises_in_a_crash():
    rng = np.random.default_rng(3)
    calm = 100 * np.exp(np.cumsum(rng.normal(0.002, 0.008, 150)))
    crash = np.concatenate([calm, calm[-1] * np.exp(np.cumsum(rng.normal(-0.02, 0.06, 30)))])
    assert chaos.stress_index(crash) > chaos.stress_index(calm)
    assert chaos.market_regime(crash).exposure < chaos.market_regime(calm).exposure


def test_dry_run_outbox_reuses_contacts():
    s = DryRunSession()
    crm = HubSpotCRM(session=s, token="x")
    f = Fund("F")
    f.add_investor("a", "Ada", "a@example.com")
    f.subscribe("a", 1000)
    crm.sync_fund(f, with_statement=True)
    crm.sync_fund(f, with_statement=True)
    creates = [o for o in s.outbox if o["method"] == "POST" and o["path"] == "/crm/v3/objects/contacts"]
    patches = [o for o in s.outbox if o["method"] == "PATCH"]
    assert len(creates) == 1 and len(patches) == 1


class RefusingBroker:
    venue = "x"

    def place_order(self, order):
        raise RuntimeError("execution reverted: slippage")


def test_execute_records_venue_failure():
    f = Fund("F")
    f.add_investor("a", "A")
    f.subscribe("a", 100_000)
    f.targets = {"BTC": 0.2, "CASH": 0.8}
    pl = plan(f, {"BTC": 100_000}, Policy(), max_step_rad=2)
    res = execute(f, pl, RefusingBroker())
    assert res[0]["status"] == "failed" and "slippage" in res[0]["reasons"][0]
    assert f.cash == 100_000 and not f.positions


ANVIL = os.environ.get("ANVIL") or shutil.which("anvil")


@pytest.mark.skipif(not ANVIL, reason="anvil not installed")
def test_router_on_anvil_reconciles():
    pytest.importorskip("web3")
    from uft.connectors.defi import Chain, DeFiMarket, RouterBroker, start_anvil, sym32, wei

    proc = start_anvil(ANVIL, port=8611)
    try:
        c = Chain("http://127.0.0.1:8611")
        A = c.accounts
        adm, fw, brk = A[0], A[1], A[2]
        osd = c.deploy("TestToken", "OSD", "OSD", sender=adm)
        weth = c.deploy("TestToken", "WETH", "WETH", sender=adm)
        oracle = c.deploy("GaiosOracle", sender=adm)
        pool = c.deploy("AMMPool", weth.address, osd.address, sender=adm)
        lend = c.deploy("LendingPool", osd.address, weth.address, oracle.address, sym32("WETH"), sender=adm)
        for who, o, e in [(adm, 40_000_000, 10_000), (fw, 1_000_000, 0), (brk, 1_000_000, 0)]:
            c.tx(osd.functions.mint(who, wei(o)), adm)
            if e:
                c.tx(weth.functions.mint(who, wei(e)), adm)
        c.tx(osd.functions.approve(pool.address, 2 ** 255), adm)
        c.tx(weth.functions.approve(pool.address, 2 ** 255), adm)
        c.tx(pool.functions.addLiquidity(wei(10_000), wei(40_000_000)), adm)
        c.tx(oracle.functions.postIndex(500, 1, b"\0" * 32), adm)
        m = DeFiMarket(c, osd, {"WETH": weth}, {"WETH": pool}, lend, oracle)
        prices = {"WETH": 4000.0, "SPY": 600.0}
        px = lambda s: prices[s] if s in prices else (m.lp_price("WETH", 4000.0) if s == "LP-WETH" else m.lend_price())
        r = RouterBroker(c, m, fw, brk, px)

        f = Fund("F", "OSD")
        f.add_investor("a", "A")
        f.subscribe("a", 1_000_000)
        f.targets = {"WETH": 0.2, "LP-WETH": 0.2, "LEND-OSD": 0.2, "SPY": 0.2, "CASH": 0.2}
        f.symbol_classes = {"WETH": "crypto", "LP-WETH": "defi", "LEND-OSD": "defi", "SPY": "equity"}
        pol = Policy(live_trading=True, allowed_venues=["amm", "defi", "broker"], max_order_notional=1e9)
        pl = plan(f, {s: px(s) for s in f.symbol_classes}, pol, venue=r.venue_for, max_step_rad=2)
        res = execute(f, pl, r, approved=True)
        assert all(x["status"] == "filled" for x in res), res
        chain = r.get_positions()
        assert f.cash == pytest.approx(chain["OSD"], rel=1e-9)
        for s in ("WETH", "LP-WETH", "LEND-OSD"):
            assert f.positions[s].qty == pytest.approx(chain[s], rel=1e-9)
        assert f.nav == pytest.approx(1_000_000, rel=0.02)   # only swap fees and slippage lost
    finally:
        proc.terminate()

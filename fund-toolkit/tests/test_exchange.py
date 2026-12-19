"""The peer-to-peer exchange, bonds and credit market on a real local chain (anvil).

Skipped when anvil or the compiled contracts are not available.
"""
import os
import shutil

import pytest

from uft import instruments as ins

ANVIL = os.environ.get("ANVIL") or shutil.which("anvil")
BUILD = os.path.join(os.path.dirname(__file__), "..", "contracts", "build", "PeerExchange.json")
pytestmark = pytest.mark.skipif(not ANVIL or not os.path.exists(BUILD), reason="needs anvil and npm run build")
DAY = 86_400


# ------------------------------------------------------------------ math (no chain)
def test_bond_math_round_trip():
    pytest.importorskip("web3")
    now = 1_782_086_400
    b = ins.BondTerms("T", "T", "Issuer", 0.05, 4, now + 5 * ins.YEAR, now + ins.YEAR // 4)
    assert ins.price(b, 0.05, now) == pytest.approx(100 + ins.accrued(b, now), abs=0.02)
    for y in (0.01, 0.05, 0.12):
        assert ins.ytm(b, ins.price(b, y, now), now) == pytest.approx(y, abs=1e-7)
    assert ins.price(b, 0.06, now) < ins.price(b, 0.05, now)
    assert 4 < ins.modified_duration(b, 0.05, now) < 5
    bill = ins.BondTerms("B", "B", "I", 0.0, 1, now + ins.YEAR // 2, now + ins.YEAR // 2)
    assert ins.price(bill, 0.04, now) == pytest.approx(100 / 1.04 ** 0.5)


# ------------------------------------------------------------------ chain fixtures
@pytest.fixture(scope="module")
def env():
    from uft.connectors.defi import Chain, start_anvil
    from uft.connectors.exchange import deploy_exchange, list_market
    proc = start_anvil(ANVIL, port=8612)
    try:
        c = Chain("http://127.0.0.1:8612")
        A = c.accounts
        admin, alice, bob, carol, fee = A[0], A[1], A[2], A[3], A[4]
        osd = c.deploy("TestToken", "OSD", "OSD", sender=admin)
        eur = c.deploy("TestToken", "Test euro", "EURx", sender=admin)
        weth = c.deploy("TestToken", "WETH", "WETH", sender=admin)
        oracle = c.deploy("GaiosOracle", sender=admin)
        stack = deploy_exchange(c, admin, osd, oracle, fee, taker_fee_bps=10)
        for w in (alice, bob, carol):
            c.tx(stack["registry"].functions.allow(w, 1, b"\0" * 32), admin)
            for t, amt in ((osd, 10_000_000), (eur, 1_000_000), (weth, 1_000)):
                c.tx(t.functions.mint(w, amt * 10 ** 18), admin)
        list_market(c, stack["dex"], admin, eur, osd, "EURx/OSD", tick=0.0001)
        yield dict(c=c, admin=admin, alice=alice, bob=bob, carol=carol, fee=fee, osd=osd, eur=eur, weth=weth,
                   oracle=oracle, **stack)
    finally:
        proc.terminate()


def _x(env):
    from uft.connectors.exchange import Exchange
    x = Exchange(env["c"], env["dex"])
    for w in ("alice", "bob", "carol"):
        x.approve(env[w])
    return x


def bal(t, w):
    return t.functions.balanceOf(w).call() / 1e18


# ------------------------------------------------------------------ order book
def test_price_time_priority_partial_fills_and_fee(env):
    x = _x(env)
    a, b, c = env["alice"], env["bob"], env["carol"]
    s = "EURx/OSD"
    x.place(a, s, "sell", 1000, 1.0850)
    x.place(b, s, "sell", 1000, 1.0840)          # better price
    x.place(a, s, "sell", 500, 1.0840)           # same price, later: behind bob
    book = x.book(s)
    assert [o["price"] for o in book["asks"]] == [1.084, 1.084, 1.085]
    assert book["asks"][0]["owner"] == b
    osd_c, eur_c, fee0 = bal(env["osd"], c), bal(env["eur"], c), bal(env["osd"], env["fee"])
    r = x.place(c, s, "buy", 1200, 1.0845)       # takes bob's 1000 then 200 of alice's at 1.084
    assert r["filled"] == pytest.approx(1200)
    assert [t["maker"] for t in r["trades"]] == [b, a]
    assert r["rested"] == 0
    assert bal(env["eur"], c) - eur_c == pytest.approx(1200)
    paid = osd_c - bal(env["osd"], c)
    assert paid == pytest.approx(1200 * 1.084 * 1.001)
    assert bal(env["osd"], env["fee"]) - fee0 == pytest.approx(1200 * 1.084 * 0.001)
    assert x.book(s)["asks"][0]["qty"] == pytest.approx(300)
    x.cancel_all(a, s)
    x.cancel_all(b, s)


def test_ioc_self_trade_unfunded_and_rest(env):
    x = _x(env)
    a, b, c = env["alice"], env["bob"], env["carol"]
    s = "EURx/OSD"
    r = x.place(a, s, "buy", 100, 1.05, ioc=True)
    assert r["filled"] == 0 and r["rested"] == 0 and x.book(s)["bids"] == []
    x.place(a, s, "buy", 100, 1.05)              # rests
    r = x.place(a, s, "sell", 50, 1.05)          # would hit own bid: that bid is cancelled, sell rests
    assert r["filled"] == 0 and r["dropped"] and r["dropped"][0]["reason"] == 1
    assert x.book(s)["bids"] == [] and x.book(s)["asks"][0]["owner"] == a
    x.cancel_all(a, s)
    # unfunded maker: bob posts a bid, then moves his OSD away; carol's sell skips it
    x.place(b, s, "buy", 100, 1.07)
    env["c"].tx(env["osd"].functions.transfer(env["admin"], env["osd"].functions.balanceOf(b).call()), b)
    x.place(c, s, "buy", 10, 1.06)
    r = x.place(a, s, "sell", 20, 1.06, ioc=True)
    assert r["dropped"][0]["reason"] == 2
    assert r["filled"] == pytest.approx(10) and r["trades"][0]["maker"] == c
    env["c"].tx(env["osd"].functions.mint(b, 10_000_000 * 10 ** 18), env["admin"])


def test_registry_gates_trading(env):
    x = _x(env)
    outsider = env["c"].accounts[9]
    env["c"].tx(env["eur"].functions.mint(outsider, 10 ** 21), env["admin"])
    x.approve(outsider, "EURx/OSD")
    with pytest.raises(Exception):
        x.place(outsider, "EURx/OSD", "sell", 10, 1.2)


# ------------------------------------------------------------------ bonds
def test_bond_coupons_follow_holder_then_maturity(env):
    from uft.connectors.exchange import Bonds, Exchange, deploy_bond, list_market
    c, admin, a, b = env["c"], env["admin"], env["alice"], env["bob"]
    now = c.timestamp
    terms = ins.BondTerms("SOV1", "Sovereign 1", "Sovereign treasury", 0.08, 4, now + 200 * DAY, now + 30 * DAY)
    issuer = c.accounts[5]
    c.tx(env["registry"].functions.allow(issuer, 1, b"\0" * 32), admin)
    c.tx(env["osd"].functions.mint(issuer, 10_000_000 * 10 ** 18), admin)
    bond = deploy_bond(c, terms, env["osd"], issuer, admin, env["registry"])
    c.tx(env["osd"].functions.approve(bond.address, 2 ** 255), issuer)
    list_market(c, env["dex"], admin, bond, env["osd"], "SOV1", tick=0.01)
    x = Exchange(c, env["dex"])
    for w in (a, b, issuer):
        x.approve(w)
    c.tx(bond.functions.issue(issuer, 1000 * 10 ** 18), issuer)
    x.place(issuer, "SOV1", "sell", 1000, 100.0)
    x.place(a, "SOV1", "buy", 600, 100.0)
    x.place(b, "SOV1", "buy", 400, 100.0)
    B = Bonds(c, {"SOV1": bond}, env["osd"])
    c.advance(30 * DAY)
    assert B.pay_coupon(issuer, "SOV1") == pytest.approx(1000 * 100 * 0.08 / 4)
    # alice sells 300 to bob after the coupon: the coupon stays with alice
    x.place(a, "SOV1", "sell", 300, 99.5)
    x.place(b, "SOV1", "buy", 300, 99.5)
    assert B.claimable(a, "SOV1") == pytest.approx(600 * 2.0)
    assert B.claimable(b, "SOV1") == pytest.approx(400 * 2.0)
    c.advance(92 * DAY)
    B.pay_coupon(issuer, "SOV1")                 # second and last coupon before maturity
    c.advance(80 * DAY)
    c.tx(bond.functions.fundPrincipal(), issuer)
    osd0 = bal(env["osd"], b)
    got = B.redeem(b, "SOV1")
    assert got == pytest.approx(700 * 100 + 400 * 2.0 + 700 * 2.0)   # face + unclaimed coupons
    assert bal(env["osd"], b) - osd0 == pytest.approx(got)


def test_bond_default_and_recovery(env):
    from uft.connectors.exchange import Bonds, deploy_bond
    c, admin, a = env["c"], env["admin"], env["alice"]
    now = c.timestamp
    issuer = c.accounts[6]
    c.tx(env["registry"].functions.allow(issuer, 1, b"\0" * 32), admin)
    terms = ins.BondTerms("HY1", "High yield 1", "Weak issuer", 0.12, 4, now + 400 * DAY, now + 10 * DAY)
    bond = deploy_bond(c, terms, env["osd"], issuer, admin, env["registry"], grace_days=5)
    c.tx(bond.functions.issue(a, 100 * 10 ** 18), issuer)
    B = Bonds(c, {"HY1": bond}, env["osd"])
    with pytest.raises(Exception):
        c.tx(bond.functions.declareDefault(), admin)          # not late yet
    c.advance(16 * DAY)
    assert bond.functions.isLate().call()
    c.tx(bond.functions.declareDefault(), admin)
    assert B.status("HY1") == "defaulted"
    c.tx(env["osd"].functions.approve(bond.address, 2 ** 255), admin)
    c.tx(bond.functions.depositRecovery(40 * 100 * 10 ** 18), admin)   # 40 per bond
    assert B.claim(a, "HY1") == pytest.approx(4000)


# ------------------------------------------------------------------ credit
def test_p2p_loan_repay_sale_and_liquidation(env):
    from uft.connectors.defi import sym32
    from uft.connectors.exchange import Credit
    c, admin, a, b, carol = env["c"], env["admin"], env["alice"], env["bob"], env["carol"]
    cm, osd, weth, oracle = env["credit"], env["osd"], env["weth"], env["oracle"]
    c.tx(oracle.functions.postPrices([sym32("WETH")], [4000 * 10 ** 18]), admin)
    for w in (a, b, carol):
        c.tx(weth.functions.approve(cm.address, 2 ** 255), w)
        c.tx(osd.functions.approve(cm.address, 2 ** 255), w)
    cr = Credit(c, cm, osd)
    # too little collateral is refused (max LTV 65%)
    with pytest.raises(Exception):
        c.tx(cm.functions.request(weth.address, sym32("WETH"), 10 * 10 ** 18, 30_000 * 10 ** 18, 800, 60 * DAY), a)
    c.tx(cm.functions.request(weth.address, sym32("WETH"), 10 * 10 ** 18, 20_000 * 10 ** 18, 800, 60 * DAY), a)
    c.tx(cm.functions.fund(0), b)
    assert cr.loan(0)["status"] == "active"
    c.advance(30 * DAY)
    c.tx(cm.functions.list(0, 20_050 * 10 ** 18), b)
    b0 = bal(osd, b)
    c.tx(cm.functions.buy(0), carol)                         # carol buys the loan from bob
    assert bal(osd, b) - b0 == pytest.approx(20_050)
    assert cr.loan(0)["lender"] == carol
    due = cr.loan(0)["due"]
    assert due == pytest.approx(ins.loan_due(20_000, 0.08, 30 * DAY), rel=1e-4)
    carol0, weth_a = bal(osd, carol), bal(weth, a)
    c.tx(cm.functions.repay(0), a)
    assert bal(osd, carol) - carol0 == pytest.approx(due, rel=1e-4)
    assert bal(weth, a) - weth_a == pytest.approx(10)
    # second loan: collateral price falls 40%, lender liquidates
    c.tx(cm.functions.request(weth.address, sym32("WETH"), 10 * 10 ** 18, 25_000 * 10 ** 18, 900, 90 * DAY), a)
    c.tx(cm.functions.fund(1), b)
    with pytest.raises(Exception):
        c.tx(cm.functions.liquidate(1), b)
    c.tx(oracle.functions.postPrices([sym32("WETH")], [2400 * 10 ** 18]), admin)
    assert cm.functions.canLiquidate(1).call()
    w0 = bal(weth, b)
    c.tx(cm.functions.liquidate(1), b)
    assert cr.loan(1)["status"] == "liquidated" and bal(weth, b) - w0 == pytest.approx(10)


# ------------------------------------------------------------------ fund on the exchange
def test_fund_trades_on_exchange_and_reconciles(env):
    from uft.connectors.exchange import ExchangeBroker
    from uft.engine import execute, plan
    from uft.fund import Fund
    from uft.guardrails import Policy
    c, admin, b = env["c"], env["admin"], env["bob"]
    x = _x(env)
    fw = c.accounts[7]
    c.tx(env["registry"].functions.allow(fw, 2, b"\0" * 32), admin)
    c.tx(env["osd"].functions.mint(fw, 100_000 * 10 ** 18), admin)
    x.place(b, "EURx/OSD", "sell", 50_000, 1.0900)
    f = Fund("T", "OSD")
    f.add_investor("i", "I")
    f.subscribe("i", 100_000)
    f.targets = {"EURx/OSD": 0.20, "CASH": 0.80}
    f.symbol_classes = {"EURx/OSD": "fx"}
    br = ExchangeBroker(x, fw, lambda s: 1.0895)
    pol = Policy(live_trading=True, max_asset_class_pct={"fx": 0.5}, max_order_notional=1e9, allowed_venues=["dex"])
    pl = plan(f, {"EURx/OSD": 1.0895}, pol, venue="dex", max_step_rad=2)
    res = execute(f, pl, br, approved=True)
    assert res[0]["status"] == "filled"
    pos = br.get_positions()["EURx/OSD"]
    assert f.positions["EURx/OSD"].qty == pytest.approx(pos)
    assert f.cash == pytest.approx(bal(env["osd"], fw))
    # a buy with no ask within 1% fails cleanly and books nothing
    br2 = ExchangeBroker(x, fw, lambda s: 0.90)
    from uft.connectors.base import Order
    with pytest.raises(RuntimeError):
        br2.place_order(Order("EURx/OSD", "buy", 100, "fx", "dex"))


# ------------------------------------------------------------------ live path: deploy script + CLI, signing with keys
ANVIL_KEY0 = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"   # anvil's public dev key, not a secret


def test_deploy_script_and_cli_gates(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from uft.connectors.defi import start_anvil
    root = os.path.join(os.path.dirname(__file__), "..")
    sys.path.insert(0, root)
    from deploy import deploy_exchange as dep
    from uft import cli
    proc = start_anvil(ANVIL, port=8613)
    try:
        monkeypatch.setenv("EXCHANGE_RPC_URL", "http://127.0.0.1:8613")
        monkeypatch.setenv("EXCHANGE_DEPLOYER_KEY", ANVIL_KEY0)
        monkeypatch.setenv("EXCHANGE_TRADER_KEY", ANVIL_KEY0)
        cfg = os.path.join(root, "deploy", "exchange.example.json")
        dep.main(["--config", cfg, "--out-dir", str(tmp_path)])
        assert json.loads(capsys.readouterr().out)["dry_run"] is True
        with pytest.raises(SystemExit):
            dep.main(["--config", cfg, "--out-dir", str(tmp_path), "--execute"])        # no chain-id confirmation
        dep.main(["--config", cfg, "--out-dir", str(tmp_path), "--execute", "--confirm-chain-id", "31337"])
        out = json.loads(capsys.readouterr().out)
        assert set(out["fx"]) == {"EURx", "GBPx"} and "DEMO-2030" in out["bonds"]
        depl = str(tmp_path / "31337.json")

        def run(*args):
            cli.main(["--dir", str(tmp_path / "fund"), *args, "--deployment", depl])
            return json.loads(capsys.readouterr().out)
        cli.main(["--dir", str(tmp_path / "fund"), "init", "Test"])
        capsys.readouterr()
        mk = run("dex-markets")
        assert {m["symbol"] for m in mk["markets"]} == {"EURx", "GBPx", "DEMO-2030"}
        r = run("dex-order", "EURx", "buy", "100", "1.08", "--approve")
        assert r["sent"] is False and "live_trading" in r["refused"]
        cli.main(["--dir", str(tmp_path / "fund"), "policy", "live_trading=true"])
        capsys.readouterr()
        r = run("dex-order", "EURx", "buy", "100", "1.08")
        assert r["sent"] is False and "approve" in r["next"]
        # fund the trader wallet with the test dollar, then send for real (signed with the key)
        from uft.live import connect
        c = connect("http://127.0.0.1:8613", "EXCHANGE_DEPLOYER_KEY")
        tusd = c.w3.eth.contract(address=out["contracts"]["Settlement"], abi=c._artifact("TestToken")["abi"])
        c.tx(tusd.functions.mint(c.accounts[0], 10 ** 24), c.accounts[0])
        r = run("dex-order", "EURx", "buy", "100", "1.08", "--approve")
        assert r["sent"] is True and r["rested"] == pytest.approx(100)
        book = run("dex-book", "EURx")
        assert book["bids"][0]["price"] == pytest.approx(1.08)
        r = run("dex-cancel", str(r["order_id"]), "--approve")
        assert r["sent"] is True and run("dex-book", "EURx")["bids"] == []
    finally:
        proc.terminate()


def test_mainnet_is_refused_without_explicit_confirmation(monkeypatch):
    from uft.connectors.defi import start_anvil
    from uft.live import connect
    proc = start_anvil(ANVIL, port=8614, chain_id=8453)      # a local node that reports Base mainnet's chain id
    try:
        monkeypatch.setenv("EXCHANGE_TRADER_KEY", ANVIL_KEY0)
        with pytest.raises(SystemExit, match="unaudited"):
            connect("http://127.0.0.1:8614")
        with pytest.raises(SystemExit, match="confirm-chain-id 8453"):
            connect("http://127.0.0.1:8614", allow_mainnet=True)
        assert connect("http://127.0.0.1:8614", allow_mainnet=True, confirm_chain_id=8453).chain_id == 8453
    finally:
        proc.terminate()


def test_testnet_tooling_smoke_keeper_snapshot(tmp_path, monkeypatch, capsys):
    """The tools for a public testnet, run against a local node: deploy, smoke test, keeper, snapshot."""
    import json
    import sys
    from uft.connectors.defi import Chain, start_anvil
    root = os.path.join(os.path.dirname(__file__), "..")
    sys.path.insert(0, root)
    from deploy import deploy_exchange, keeper, smoke_test, snapshot
    proc = start_anvil(ANVIL, port=8615)
    try:
        monkeypatch.setenv("EXCHANGE_RPC_URL", "http://127.0.0.1:8615")
        monkeypatch.setenv("EXCHANGE_DEPLOYER_KEY", ANVIL_KEY0)
        deploy_exchange.main(["--config", os.path.join(root, "deploy", "exchange.example.json"), "--out-dir", str(tmp_path),
                              "--execute", "--confirm-chain-id", "31337"])
        assert smoke_test.main(["--confirm-chain-id", "31337", "--out-dir", str(tmp_path)]) == 0
        rep = json.load(open(tmp_path / "31337.smoke.json"))
        assert rep["passed"] and len(rep["steps"]) == 7
        (tmp_path / "p.json").write_text('{"EURx": 1.09, "GBPx": 1.27}')
        cfg = json.load(open(os.path.join(root, "deploy", "keeper.example.json")))
        cfg.update(fx={}, price_file=str(tmp_path / "p.json"))
        (tmp_path / "k.json").write_text(json.dumps(cfg))
        args = ["--config", str(tmp_path / "k.json"), "--deployment", str(tmp_path / "31337.json"), "--confirm-chain-id", "31337", "--once"]
        keeper.main(args)
        (tmp_path / "p.json").write_text('{"EURx": 1.60, "GBPx": 1.27}')     # a 47% jump is held back
        capsys.readouterr()
        keeper.main(args)
        last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert "EURx" in last["held_back"] and "GBPx" in last["posted"]
        snap = snapshot.snapshot(Chain("http://127.0.0.1:8615"), json.load(open(tmp_path / "31337.json")))
        assert snap["trades_total"] == 2 and len(snap["members"]) == 3
        assert snap["loans"][0]["status"] == "repaid" and snap["oracle"]["prices"]["EURx"] == pytest.approx(1.09)
        assert {m["kind"] for m in snap["markets"]} == {"fx", "bond"}
    finally:
        proc.terminate()

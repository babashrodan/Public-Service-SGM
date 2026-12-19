"""Exercise a deployed exchange end to end on a testnet, and report pass/fail.

    python deploy/smoke_test.py --confirm-chain-id 84532

Uses the deployer wallet (EXCHANGE_DEPLOYER_KEY: exchange admin, KYC officer,
oracle reporter and owner of the test tokens, as deploy_exchange.py leaves it)
plus two throwaway member wallets created for this run. The deployer sends each
a little gas (--gas-each). Their keys live only in memory for the run.

Steps: KYC both members, mint test dollars and euros, cross an EURx order
between them, deploy a short-dated SMOKE bond, sell it to a member, pay and claim
a coupon, then a loan between the members (request, fund, repay) against EURx
collateral priced by the oracle. Writes deployments/<chain_id>.smoke.json.
Refuses mainnets outright.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from uft import instruments as ins  # noqa: E402
from uft.cli import _load_dotenv  # noqa: E402
from uft.connectors.defi import sym32  # noqa: E402
from uft.connectors.exchange import Bonds, Credit, Exchange, deploy_bond, list_market  # noqa: E402
from uft.live import MAINNETS, connect, load_deployment, network_name  # noqa: E402

DAY = 86_400


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deployment", default=None)
    ap.add_argument("--rpc", default=None)
    ap.add_argument("--confirm-chain-id", type=int, required=True)
    ap.add_argument("--gas-each", type=float, default=0.002, help="native gas sent to each throwaway wallet")
    ap.add_argument("--out-dir", default=os.path.join(HERE, "..", "deployments"))
    a = ap.parse_args(argv)
    _load_dotenv(os.path.join(HERE, "..", ".env"))
    from eth_account import Account
    members = [Account.create() for _ in range(2)]
    c = connect(a.rpc, "EXCHANGE_DEPLOYER_KEY", confirm_chain_id=a.confirm_chain_id, extra_keys=[m.key.hex() for m in members])
    if c.chain_id in MAINNETS:
        raise SystemExit("refused: the smoke test mints and trades test assets; never run it on a mainnet")
    me, A, B = c.accounts[0], c.accounts[1], c.accounts[2]
    for addr, name in ((me, "Deployer"), (A, "Member A"), (B, "Member B")):
        c.label(addr, name)
    d = load_deployment(a.deployment or os.path.join(a.out_dir, f"{c.chain_id}.json"), c)
    meta, dex, reg, credit = d["meta"], d["dex"], d["registry"], d["credit"]
    abi = lambda n: c._artifact(n)["abi"]
    settle = c.w3.eth.contract(address=meta["contracts"]["Settlement"], abi=abi("TestToken"))
    oracle = c.w3.eth.contract(address=meta["contracts"]["GaiosOracle"], abi=abi("GaiosOracle"))
    fx_sym = next(iter(meta["fx"]))
    fx = c.w3.eth.contract(address=meta["fx"][fx_sym], abi=abi("TestToken"))
    unit = 10 ** settle.functions.decimals().call()
    fx_unit = 10 ** fx.functions.decimals().call()

    steps, ok_all = [], True

    def step(name, fn):
        nonlocal ok_all
        n0 = len(c.txlog)
        t0 = time.time()
        try:
            detail = fn() or ""
            steps.append({"step": name, "ok": True, "detail": detail, "txs": [t["hash"] for t in c.txlog[n0:]],
                          "seconds": round(time.time() - t0, 1)})
            print(f"PASS  {name}  {detail}")
        except Exception as e:
            ok_all = False
            steps.append({"step": name, "ok": False, "error": f"{type(e).__name__}: {e}"[:400],
                          "txs": [t["hash"] for t in c.txlog[n0:]]})
            print(f"FAIL  {name}  {e}")
            traceback.print_exc(limit=2)
        return ok_all

    print(f"{network_name(c.chain_id)} (chain {c.chain_id}); deployer {me}")

    def gas():
        for w in (A, B):
            h = c.w3.eth.send_transaction({"from": me, "to": w, "value": int(a.gas_each * 1e18)})
            c.w3.eth.wait_for_transaction_receipt(h, poll_latency=c.poll)
        return f"{a.gas_each} each"

    def kyc():
        for w in (A, B):
            c.tx(reg.functions.allow(w, 1, sym32("smoke-test")), me, "KYC approve")
        return "both members on the access list"

    def mint():
        c.tx(settle.functions.mint(A, 100_000 * unit), me, "mint test dollars")
        c.tx(settle.functions.mint(B, 100_000 * unit), me, "mint test dollars")
        c.tx(fx.functions.mint(B, 50_000 * fx_unit), me, f"mint {fx_sym}")
        return f"100,000 test dollars each; 50,000 {fx_sym} to B"

    x = Exchange(c, dex)

    def trade():
        x.approve(A)
        x.approve(B)
        r1 = x.place(A, fx_sym, "buy", 1_000, 1.10)
        r2 = x.place(B, fx_sym, "sell", 1_000, 1.09)
        assert r1["rested"] == 1_000, r1
        assert r2["filled"] == 1_000 and r2["trades"][0]["maker"] == A, r2
        assert fx.functions.balanceOf(A).call() == 1_000 * fx_unit
        return f"B sold 1,000 {fx_sym} to A at {r2['trades'][0]['price']}"

    smoke = {}

    def bond():
        now = c.timestamp
        terms = ins.BondTerms("SMOKE", "Smoke test 8% bond", "Smoke issuer", 0.08, 12, now + 30 * DAY, now + DAY)
        b = deploy_bond(c, terms, settle, me, me, reg)
        smoke["bond"] = b
        list_market(c, dex, me, b, settle, f"SMOKE-{now}", tick=0.01)
        x.refresh()
        smoke["sym"] = f"SMOKE-{now}"
        c.tx(b.functions.issue(me, 100 * 10 ** 18), me, "issue SMOKE")
        x.approve(me, smoke["sym"])
        x.place(me, smoke["sym"], "sell", 100, 100.0)
        r = x.place(A, smoke["sym"], "buy", 100, 100.0)
        assert r["filled"] == 100, r
        return f"bond {b.address}, 100 sold to A at 100"

    def coupon():
        b = smoke["bond"]
        c.tx(settle.functions.mint(me, 10_000 * unit), me, "mint coupon money")
        c.tx(settle.functions.approve(b.address, 2 ** 255), me, "approve coupon")
        B_ = Bonds(c, {"SMOKE": b}, settle)
        paid = B_.pay_coupon(me, "SMOKE")
        got = B_.claim(A, "SMOKE")
        assert abs(got - paid) < 1e-9 and abs(paid - 100 * 100 * 0.08 / 12) < 1e-6, (paid, got)
        c.tx(dex.functions.setMarketActive(x.markets[smoke["sym"]]["id"], False), me, "close SMOKE market")
        return f"coupon {paid:,.4f} paid and claimed by A"

    def loan():
        c.tx(oracle.functions.postPrices([sym32(fx_sym)], [int(1.10 * 10 ** 18)]), me, "post price")
        for w in (A, B):
            c.tx(settle.functions.approve(credit.address, 2 ** 255), w, "approve credit")
            c.tx(fx.functions.approve(credit.address, 2 ** 255), w, "approve credit")
        c.tx(credit.functions.request(fx.address, sym32(fx_sym), 20_000 * fx_unit, 10_000 * unit, 900, 30 * DAY), B, "request loan")
        cr = Credit(c, credit, settle)
        lid = cr.count() - 1
        c.tx(credit.functions.fund(lid), A, "fund loan")
        c.tx(credit.functions.repay(lid), B, "repay loan")
        ln = cr.loan(lid)
        assert ln["status"] == "repaid", ln
        return f"loan {lid}: 10,000 lent A->B against 20,000 {fx_sym}, repaid"

    for name, fn in (("send gas to throwaway wallets", gas), ("KYC both members", kyc), ("mint test assets", mint),
                     (f"cross an {fx_sym} order between members", trade), ("issue and sell a short bond", bond),
                     ("pay and claim a coupon", coupon), ("member loan: request, fund, repay", loan)):
        if not step(name, fn):
            break

    out = {"network": network_name(c.chain_id), "chain_id": c.chain_id, "passed": ok_all, "steps": steps,
           "members": [A, B], "transactions": len(c.txlog)}
    os.makedirs(a.out_dir, exist_ok=True)
    path = os.path.join(a.out_dir, f"{c.chain_id}.smoke.json")
    with open(path, "w") as f:
        json.dump(out, f, indent=2)
    print(f"{'ALL PASSED' if ok_all else 'FAILED'}: {sum(s['ok'] for s in steps)}/{len(steps)} steps, report {path}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
